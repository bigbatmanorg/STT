"""Paste keystrokes on Wayland through the XDG RemoteDesktop portal (keyboard only).

Adapted from the earlier dictation4me-lite project (MIT), desktop/portal.py and
desktop/remote_desktop.py, ported from dbus-next to dbus-fast (same API).

The desktop asks the user once ("allow input control?"). With persist mode
"until revoked" the portal returns a restore token, so later sessions start
without a dialog. The token is stored in a private file.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Any

from . import APP_ID, AppError

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
KEYBOARD = 1
PERSIST_UNTIL_REVOKED = 2
CONSENT_TIMEOUT = 120.0
KEY_GAP = 0.012

# Linux evdev key codes
PASTE_KEYS = {"ctrl+v": [29, 47], "ctrl+shift+v": [29, 42, 47], "shift+insert": [42, 110]}


async def _add_match(bus: Any, rule: str) -> None:
    from dbus_fast import Message

    await bus.call(
        Message(
            destination="org.freedesktop.DBus",
            path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus",
            member="AddMatch",
            signature="s",
            body=[rule],
        )
    )


async def _register_app(bus: Any) -> None:
    """Tell the portal our app id (it needs the installed <APP_ID>.desktop entry)."""
    from dbus_fast import Message, MessageType

    try:
        reply = await asyncio.wait_for(
            bus.call(
                Message(
                    destination=PORTAL,
                    path=PORTAL_PATH,
                    interface="org.freedesktop.host.portal.Registry",
                    member="Register",
                    signature="sa{sv}",
                    body=[APP_ID, {}],
                )
            ),
            timeout=3,
        )
    except (TimeoutError, OSError):
        return  # old portal without the registry: nothing to register
    if reply.message_type != MessageType.ERROR:
        return
    if reply.error_name in ("org.freedesktop.DBus.Error.ServiceUnknown",
                            "org.freedesktop.DBus.Error.NameHasNoOwner"):  # fmt: skip
        raise AppError(
            "The desktop portal service (xdg-desktop-portal) is not running, so paste and "
            "global shortcuts are unavailable. Install or start xdg-desktop-portal."
        )
    if reply.error_name != "org.freedesktop.DBus.Error.UnknownMethod":
        raise AppError(
            "The desktop does not know this app, so it cannot allow paste or shortcuts. "
            "Run 'stt install' once, then restart STT."
        )


async def _request(
    bus: Any,
    member: str,
    signature: str,
    args: list[Any],
    options: dict[str, Any],
    timeout: float,
    interface: str = REMOTE,
    what: str = "input-control",
    denied: AppError | None = None,
) -> dict[str, Any]:
    """Call a portal method that answers through a Request object.

    ``denied`` is raised when the user declines (default: PasteDenied)."""
    from dbus_fast import Message, MessageType, Variant

    options = dict(options, handle_token=Variant("s", "stt" + secrets.token_hex(6)))
    answers: dict[str, list[Any]] = {}
    arrived = asyncio.Event()

    def receive(msg: Any) -> None:
        if msg.message_type == MessageType.SIGNAL and msg.interface == REQUEST and msg.member == "Response":
            answers[msg.path] = msg.body
            arrived.set()

    bus.add_message_handler(receive)
    try:
        await _add_match(bus, f"type='signal',interface='{REQUEST}',member='Response'")
        reply = await bus.call(
            Message(
                destination=PORTAL,
                path=PORTAL_PATH,
                interface=interface,
                member=member,
                signature=signature,
                body=[*args, options],
            )
        )
        if reply.message_type == MessageType.ERROR:
            raise AppError(f"The desktop refused the {what} request ({reply.error_name}).")
        handle = reply.body[0]
        try:
            async with asyncio.timeout(timeout):
                while handle not in answers:
                    arrived.clear()
                    await arrived.wait()
        except TimeoutError:
            raise AppError(f"The desktop did not answer the {what} request in time.") from None
    finally:
        bus.remove_message_handler(receive)
    code, results = answers[handle]
    if code == 1:
        raise denied or PasteDenied("Automatic paste was not allowed. The text is on the clipboard.")
    if code != 0:
        raise AppError(f"The desktop could not complete the {what} request.")
    return results


class PasteDenied(AppError):
    pass


class RemoteDesktopKeyboard:
    """Keeps one portal session open on a private event-loop thread."""

    def __init__(self, token_path: Path):
        self.token_path = token_path
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._bus: Any = None
        self._session: str | None = None
        self._guard = threading.Lock()

    def _token(self) -> str:
        try:
            return self.token_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _save_token(self, token: str) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(prefix=".token-", dir=self.token_path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token)
        os.replace(tmp, self.token_path)

    def send_keys(self, keycodes: list[int]) -> None:
        try:
            self._run(self._send(keycodes), CONSENT_TIMEOUT + 10)
        except _SessionLost:
            self._run(self._send(keycodes), CONSENT_TIMEOUT + 10)  # one fresh session

    def _run(self, coroutine: Any, timeout: float) -> Any:
        with self._guard:
            if self._loop is None:
                ready = threading.Event()

                def runner() -> None:
                    loop = asyncio.new_event_loop()
                    self._loop = loop
                    ready.set()
                    loop.run_forever()
                    loop.close()

                self._thread = threading.Thread(target=runner, name="stt-portal", daemon=True)
                self._thread.start()
                ready.wait(3)
        assert self._loop is not None
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        try:
            return future.result(timeout)
        except TimeoutError:
            future.cancel()
            raise AppError("No answer from the desktop's input-control service.") from None

    async def _send(self, keycodes: list[int]) -> None:
        from dbus_fast import Message, MessageType

        await self._ensure_session()
        presses = [(k, 1) for k in keycodes] + [(k, 0) for k in reversed(keycodes)]
        for code, state in presses:
            reply = await self._bus.call(
                Message(
                    destination=PORTAL,
                    path=PORTAL_PATH,
                    interface=REMOTE,
                    member="NotifyKeyboardKeycode",
                    signature="oa{sv}iu",
                    body=[self._session, {}, code, state],
                )
            )
            if reply.message_type == MessageType.ERROR:
                self._session = None  # closed by the desktop (e.g. permission revoked)
                raise _SessionLost
            await asyncio.sleep(KEY_GAP)

    async def _ensure_session(self) -> None:
        if self._session and self._bus and self._bus.connected:
            return
        try:
            from dbus_fast import MessageType, Variant
            from dbus_fast.aio import MessageBus
        except ImportError as exc:
            raise AppError("The dbus-fast package is missing; reinstall STT.") from exc
        if not (self._bus and self._bus.connected):
            try:
                self._bus = await MessageBus().connect()
            except Exception as exc:
                raise AppError(f"Cannot connect to the desktop session bus: {exc}") from exc

            def closed(msg: Any) -> None:
                if (
                    msg.message_type == MessageType.SIGNAL
                    and msg.interface == SESSION
                    and msg.member == "Closed"
                    and msg.path == self._session
                ):
                    self._session = None

            self._bus.add_message_handler(closed)
            await _add_match(self._bus, f"type='signal',interface='{SESSION}'")
            await _register_app(self._bus)
        created = await _request(
            self._bus,
            "CreateSession",
            "a{sv}",
            [],
            {"session_handle_token": Variant("s", "stt" + secrets.token_hex(6))},
            15,
        )
        session = created["session_handle"].value
        select = {"types": Variant("u", KEYBOARD), "persist_mode": Variant("u", PERSIST_UNTIL_REVOKED)}
        token = self._token()
        if token:
            select["restore_token"] = Variant("s", token)
        await _request(self._bus, "SelectDevices", "oa{sv}", [session], select, 15)
        try:
            started = await _request(self._bus, "Start", "osa{sv}", [session, ""], {}, CONSENT_TIMEOUT)
        except PasteDenied:
            self.token_path.unlink(missing_ok=True)  # declined or revoked: ask again next time
            raise
        new_token = started.get("restore_token")
        if new_token is not None and new_token.value:
            self._save_token(new_token.value)
        devices = started.get("devices")
        if devices is not None and not devices.value & KEYBOARD:
            raise PasteDenied("Keyboard control was not granted. The text is on the clipboard.")
        self._session = session

    async def _close_session(self) -> None:
        from dbus_fast import Message

        if self._bus and self._session:
            with contextlib.suppress(Exception):
                await self._bus.call(
                    Message(destination=PORTAL, path=self._session, interface=SESSION, member="Close")
                )
        self._session = None
        if self._bus:
            self._bus.disconnect()
            self._bus = None

    def close(self) -> None:
        loop = self._loop
        if loop and not loop.is_closed():
            with contextlib.suppress(Exception):
                asyncio.run_coroutine_threadsafe(self._close_session(), loop).result(3)
            loop.call_soon_threadsafe(loop.stop)
        if self._thread:
            self._thread.join(3)
        self._loop = self._thread = None


class _SessionLost(Exception):
    pass
