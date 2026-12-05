"""Global shortcut through the XDG GlobalShortcuts portal (KDE Plasma, GNOME 48+).

Design adapted from the earlier dictation4me-lite project (MIT), desktop/portal.py:
bind only when asked (KDE shows its own dialog for every BindShortcuts call),
track Deactivated to know when the keys are released, ignore auto-repeat.

The desktop keeps the binding for this app id, so after one "Set up shortcut"
the shortcut works at every start without a dialog.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import AppError, hotkey
from .portal import PORTAL, SESSION, _add_match, _register_app, _request

SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts"
SHORTCUT_ID = "toggle-dictation"
DESCRIPTION = "Start / stop dictation"
PREFERRED_TRIGGER = "CTRL+ALT+D"  # XDG shortcuts specification syntax
REPEAT_WINDOW = 1.0  # an Activated without Deactivated within this window is auto-repeat
BIND_TIMEOUT = 300.0  # the user may take a while in the desktop's dialog


@dataclass(frozen=True)
class ShortcutStatus:
    available: bool  # the portal session is up (shortcuts can be bound)
    trigger: str = ""  # what the desktop bound, e.g. "Ctrl+Alt+D"; "" = not set up
    message: str = ""  # an error or hint for the user


def _trigger_of(shortcuts: list[Any]) -> str | None:
    """The trigger description of our shortcut, '' if bound without a key, None if absent."""
    for name, attrs in shortcuts:
        if name == SHORTCUT_ID:
            value = attrs.get("trigger_description")
            return value.value if value is not None else ""
    return None


class GlobalShortcut:
    """Runs on a private event-loop thread. ``on_activate`` and ``on_status`` are
    called from that thread."""

    def __init__(self, on_activate: Callable[[], None], on_status: Callable[[ShortcutStatus], None]):
        self.on_activate = on_activate
        self.on_status = on_status
        self.status = ShortcutStatus(False, "", "Connecting to the desktop…")
        self.released = threading.Event()
        self.released.set()
        self._last_activated = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._bus: Any = None
        self._session: str | None = None
        self._ready = threading.Event()

    # ------------------------------------------------------------ public API

    def start(self) -> None:
        self._thread = threading.Thread(target=self._main, name="stt-shortcut", daemon=True)
        self._thread.start()

    def bind(self) -> str:
        """Ask the desktop to bind the shortcut (it shows its own dialog).
        Blocks until the user is done; returns the trigger. Raises AppError."""
        if not self._ready.wait(10) or self._loop is None or self._session is None:
            raise AppError(self.status.message or "The desktop's shortcut service is not available.")
        future = asyncio.run_coroutine_threadsafe(self._bind(), self._loop)
        try:
            return future.result(BIND_TIMEOUT + 5)
        except TimeoutError:
            future.cancel()
            raise AppError("The desktop did not finish the shortcut setup in time.") from None

    def wait_released(self, timeout: float) -> bool:
        return self.released.wait(timeout)

    def close(self) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            with contextlib.suppress(Exception):
                asyncio.run_coroutine_threadsafe(self._close(), loop).result(3)
            loop.call_soon_threadsafe(loop.stop)
        if self._thread is not None:
            self._thread.join(3)
        self.released.set()

    # ------------------------------------------------------------ internals

    def _report(self, status: ShortcutStatus) -> None:
        self.status = status
        self.on_status(status)

    def _main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._connect())
        except AppError as exc:
            self._report(ShortcutStatus(False, "", str(exc)))
        except Exception as exc:
            self._report(ShortcutStatus(False, "", f"The desktop's shortcut service is unavailable ({exc})."))
        finally:
            self._ready.set()
        if self._session is not None:
            loop.run_forever()
        loop.close()

    def handle_signal(self, member: str, body: list[Any]) -> None:
        """Process a GlobalShortcuts signal (separate for tests)."""
        if len(body) < 2 or body[0] != self._session:
            return
        if member == "ShortcutsChanged":
            trigger = _trigger_of(body[1])
            if trigger is not None:
                self._report(ShortcutStatus(True, trigger, "" if trigger else "No key is assigned."))
            return
        if body[1] != SHORTCUT_ID:
            return
        now = time.monotonic()
        if member == "Activated":
            repeat = not self.released.is_set() and now - self._last_activated < REPEAT_WINDOW
            self._last_activated = now
            self.released.clear()
            if not repeat:
                self.on_activate()
        elif member == "Deactivated":
            self.released.set()

    async def _connect(self) -> None:
        try:
            from dbus_fast import MessageType, Variant
            from dbus_fast.aio import MessageBus
        except ImportError as exc:
            raise AppError("The dbus-fast package is missing; reinstall STT.") from exc
        try:
            bus = await MessageBus().connect()
        except Exception as exc:
            raise AppError(f"Cannot connect to the desktop session bus: {exc}") from exc
        self._bus = bus

        def receive(msg: Any) -> None:
            if msg.message_type == MessageType.SIGNAL and msg.interface == SHORTCUTS:
                self.handle_signal(msg.member, list(msg.body))

        bus.add_message_handler(receive)
        await _add_match(bus, f"type='signal',interface='{SHORTCUTS}'")
        await _register_app(bus)
        created = await _request(
            bus, "CreateSession", "a{sv}", [],
            {"session_handle_token": Variant("s", "stt" + secrets.token_hex(6))}, 15,
            interface=SHORTCUTS, what="shortcut",
        )  # fmt: skip
        self._session = created["session_handle"].value
        listed = await _request(
            bus, "ListShortcuts", "oa{sv}", [self._session], {}, 15, interface=SHORTCUTS, what="shortcut"
        )
        trigger = _trigger_of(listed["shortcuts"].value if "shortcuts" in listed else [])
        if trigger is None:
            self._report(ShortcutStatus(True, "", "Not set up yet."))
        else:
            self._report(ShortcutStatus(True, trigger, "" if trigger else "No key is assigned."))

    async def _bind(self) -> str:
        from dbus_fast import Variant

        result = await _request(
            self._bus, "BindShortcuts", "oa(sa{sv})sa{sv}",
            [self._session, [[SHORTCUT_ID, {
                "description": Variant("s", DESCRIPTION),
                "preferred_trigger": Variant("s", PREFERRED_TRIGGER),
            }]], ""],
            {}, BIND_TIMEOUT, interface=SHORTCUTS, what="shortcut",
            denied=AppError("Shortcut setup was cancelled."),
        )  # fmt: skip
        bound = result["shortcuts"].value if "shortcuts" in result else []
        trigger = _trigger_of(bound)
        if trigger is None:
            raise AppError("The desktop did not bind the shortcut.")
        self._report(ShortcutStatus(True, trigger, "" if trigger else "No key is assigned."))
        return trigger

    async def _close(self) -> None:
        from dbus_fast import Message

        if self._bus is not None and self._session is not None:
            with contextlib.suppress(Exception):
                await self._bus.call(
                    Message(destination=PORTAL, path=self._session, interface=SESSION, member="Close")
                )
        self._session = None
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None


class WindowsShortcut:
    """Windows: STT registers the shortcut itself (``RegisterHotKey``); no dialog.

    ``keys`` is the setting's text form (stt/hotkey.py), default Ctrl+Alt+D. Same
    interface as ``GlobalShortcut``, plus ``change``. ``on_activate`` runs on the
    hotkey thread.
    """

    def __init__(
        self,
        on_activate: Callable[[], None],
        on_status: Callable[[ShortcutStatus], None],
        keys: str = hotkey.DEFAULT,
    ):
        from . import win32

        self.win32 = win32
        self.on_activate = on_activate
        self.on_status = on_status
        self.status = ShortcutStatus(False, "", "Registering the shortcut…")
        self._hotkey: Any = None
        self.taken_over = False  # held by a keyboard hook, not RegisterHotKey
        try:
            self.keys = hotkey.parse(keys)
        except ValueError:
            self.keys = hotkey.parse(hotkey.DEFAULT)

    def _report(self, status: ShortcutStatus) -> None:
        self.status = status
        self.on_status(status)

    def _register(self, keys: hotkey.Hotkey) -> str:
        """Register ``keys``; '' on success, else why not. Keys that Windows or another
        program already registered are taken over with a keyboard hook."""
        registered = self.win32.Hotkey(keys.modifiers, keys.vk, self.on_activate)
        if registered.start():
            self._hotkey, self.keys, self.taken_over = registered, keys, False
            return ""
        hooked = self.win32.KeyboardHook(keys.modifiers, keys.vk, self.on_activate)
        if hooked.start():
            self._hotkey, self.keys, self.taken_over = hooked, keys, True
            return ""
        return f"{registered.error} Taking it over failed too: {hooked.error}"

    def _trigger(self) -> str:
        return (
            f"{self.keys.label} (taken over from Windows or another program)"
            if self.taken_over
            else self.keys.label
        )

    def start(self) -> None:
        error = self._register(self.keys)
        if error:
            self._report(ShortcutStatus(False, "", f"{self.keys.label} could not be registered: {error}"))
        else:
            self._report(ShortcutStatus(True, self._trigger(), ""))

    def bind(self) -> str:
        """Register again (e.g. after the program that held the keys quit)."""
        if self.status.available:
            return self._trigger()
        self.close()
        self.start()
        if not self.status.available:
            raise AppError(self.status.message)
        return self._trigger()

    def change(self, text: str) -> str:
        """Switch to other keys at once. When Windows refuses them, the previous keys
        stay registered and AppError says why. Returns the new label."""
        try:
            new = hotkey.parse(text)
        except ValueError as exc:
            raise AppError(str(exc)) from None
        old, was_on = self.keys, self.status.available
        self.close()
        error = self._register(new)
        if error:
            if was_on and not self._register(old):
                self._report(ShortcutStatus(True, self._trigger(), ""))
                raise AppError(f"{new.label} could not be registered: {error} {old.label} is still in use.")
            raise AppError(f"{new.label} could not be registered: {error}")
        self._report(ShortcutStatus(True, self._trigger(), ""))
        return self._trigger()

    def wait_released(self, timeout: float) -> bool:
        keys = (*self.win32.MODIFIER_KEYS, self.keys.vk)
        return self.win32.wait_keys_released(keys, timeout)

    def close(self) -> None:
        if self._hotkey is not None:
            self._hotkey.close()
            self._hotkey = None
