"""RemoteDesktopKeyboard against a fake portal on a private dbus-daemon.

Exercises the real D-Bus protocol path: Registry.Register, CreateSession,
SelectDevices (restore token), Start (consent result), NotifyKeyboardKeycode.
"""

import asyncio
import shutil
import subprocess
import threading

import pytest

pytest.importorskip("dbus_fast")
if shutil.which("dbus-daemon") is None:
    pytest.skip("dbus-daemon is not installed", allow_module_level=True)

from dbus_fast import Message, Variant  # noqa: E402
from dbus_fast.aio import MessageBus  # noqa: E402
from dbus_fast.service import ServiceInterface, method  # noqa: E402

from stt import APP_ID, AppError  # noqa: E402
from stt.portal import PASTE_KEYS, PasteDenied, RemoteDesktopKeyboard  # noqa: E402

PATH = "/org/freedesktop/portal/desktop"


class FakePortal:
    def __init__(self, address: str, answer: int = 0, trigger: str | None = None):
        self.address = address
        self.answer = answer  # Start response code: 0 ok, 1 denied
        self.calls: list[tuple] = []
        self.keys: list[tuple[int, int]] = []
        self.trigger: str | None = trigger  # GlobalShortcuts: bound trigger, None = not bound
        self.session = ""
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        assert self.ready.wait(5)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._serve())
        self.loop.run_forever()

    async def _serve(self):
        bus = await MessageBus(bus_address=self.address).connect()
        portal = self

        def respond(sender: str, token: str, results: dict, code: int = 0) -> str:
            path = f"{PATH}/request/{sender[1:].replace('.', '_')}/{token}"
            portal.loop.call_later(
                0.01,
                lambda: bus.send(
                    Message.new_signal(
                        path, "org.freedesktop.portal.Request", "Response", "ua{sv}", [code, results]
                    )
                ),
            )
            return path

        class Registry(ServiceInterface):
            def __init__(self):
                super().__init__("org.freedesktop.host.portal.Registry")

            @method()
            def Register(self, app_id: "s", options: "a{sv}"):  # noqa: F821, N802
                portal.calls.append(("Register", app_id))

        class Remote(ServiceInterface):
            def __init__(self):
                super().__init__("org.freedesktop.portal.RemoteDesktop")
                self.sender = ""

            @method()
            def CreateSession(self, options: "a{sv}") -> "o":  # noqa: F821, N802
                portal.calls.append(("CreateSession",))
                session = f"{PATH}/session/s{len(portal.calls)}"
                return respond(
                    portal.sender, options["handle_token"].value, {"session_handle": Variant("s", session)}
                )

            @method()
            def SelectDevices(self, session: "o", options: "a{sv}") -> "o":  # noqa: F821, N802
                token = options.get("restore_token")
                portal.calls.append(("SelectDevices", options["types"].value, token.value if token else None))
                return respond(portal.sender, options["handle_token"].value, {})

            @method()
            def Start(self, session: "o", parent: "s", options: "a{sv}") -> "o":  # noqa: F821, N802
                portal.calls.append(("Start",))
                results = {"devices": Variant("u", 1), "restore_token": Variant("s", "tok-2")}
                return respond(
                    portal.sender,
                    options["handle_token"].value,
                    results if portal.answer == 0 else {},
                    portal.answer,
                )

            @method()
            def NotifyKeyboardKeycode(
                self,
                session: "o",
                options: "a{sv}",
                code: "i",  # noqa: F821, N802
                state: "u",
            ):  # noqa: F821
                portal.keys.append((code, state))

        class Shortcuts(ServiceInterface):
            def __init__(self):
                super().__init__("org.freedesktop.portal.GlobalShortcuts")

            def _list(self):
                if portal.trigger is None:
                    return []
                return [["toggle-dictation", {"trigger_description": Variant("s", portal.trigger)}]]

            @method()
            def CreateSession(self, options: "a{sv}") -> "o":  # noqa: N802
                portal.session = f"{PATH}/session/gs{len(portal.calls)}"
                portal.calls.append(("GS.CreateSession",))
                return respond(
                    portal.sender,
                    options["handle_token"].value,
                    {"session_handle": Variant("s", portal.session)},
                )

            @method()
            def ListShortcuts(self, session: "o", options: "a{sv}") -> "o":  # noqa: N802
                portal.calls.append(("GS.ListShortcuts",))
                return respond(
                    portal.sender,
                    options["handle_token"].value,
                    {"shortcuts": Variant("a(sa{sv})", self._list())},
                )

            @method()
            def BindShortcuts(
                self, session: "o", shortcuts: "a(sa{sv})", parent: "s", options: "a{sv}"
            ) -> "o":  # noqa: N802
                name, attrs = shortcuts[0]
                portal.calls.append(("GS.BindShortcuts", name, attrs["preferred_trigger"].value))
                if portal.answer == 0:
                    portal.trigger = "Ctrl+Alt+D"
                return respond(
                    portal.sender,
                    options["handle_token"].value,
                    {"shortcuts": Variant("a(sa{sv})", self._list())} if portal.answer == 0 else {},
                    portal.answer,
                )

        def emit(member: str, shortcut_id: str = "toggle-dictation"):
            body = [portal.session, shortcut_id, 0, {}]
            bus.send(
                Message.new_signal(PATH, "org.freedesktop.portal.GlobalShortcuts", member, "osta{sv}", body)
            )

        portal.emit = lambda member, sid="toggle-dictation": portal.loop.call_soon_threadsafe(
            emit, member, sid
        )
        bus.export(PATH, Registry())
        bus.export(PATH, Remote())
        bus.export(PATH, Shortcuts())

        def track_sender(msg):
            if msg.member == "Register":
                portal.sender = msg.sender

        bus.add_message_handler(track_sender)
        await bus.request_name("org.freedesktop.portal.Desktop")
        self.ready.set()


# No <servicedir>: the default session config would auto-start the real
# xdg-desktop-portal on the private bus (it did, and outlived the tests).
BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:dir={dir}</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


@pytest.fixture
def bus_address(monkeypatch, tmp_path):
    config = tmp_path / "bus.conf"
    config.write_text(BUS_CONFIG.format(dir=tmp_path))
    proc = subprocess.Popen(
        ["dbus-daemon", f"--config-file={config}", "--nofork", "--print-address"],
        stdout=subprocess.PIPE,
        text=True,
    )
    address = proc.stdout.readline().strip()
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
    yield address
    proc.terminate()
    proc.wait(5)


def test_first_paste_asks_and_stores_token_then_reuses_session(bus_address, tmp_path):
    portal = FakePortal(bus_address)
    kb = RemoteDesktopKeyboard(tmp_path / "token")
    try:
        kb.send_keys(PASTE_KEYS["ctrl+v"])
        kb.send_keys(PASTE_KEYS["ctrl+v"])
    finally:
        kb.close()
    assert portal.calls == [("Register", APP_ID), ("CreateSession",), ("SelectDevices", 1, None), ("Start",)]
    assert portal.keys == [(29, 1), (47, 1), (47, 0), (29, 0)] * 2
    assert (tmp_path / "token").read_text() == "tok-2"
    assert (tmp_path / "token").stat().st_mode & 0o077 == 0


def test_restore_token_is_sent(bus_address, tmp_path):
    (tmp_path / "token").write_text("tok-1")
    portal = FakePortal(bus_address)
    kb = RemoteDesktopKeyboard(tmp_path / "token")
    try:
        kb.send_keys(PASTE_KEYS["shift+insert"])
    finally:
        kb.close()
    assert ("SelectDevices", 1, "tok-1") in portal.calls
    assert portal.keys == [(42, 1), (110, 1), (110, 0), (42, 0)]


def test_denied_forgets_token(bus_address, tmp_path):
    (tmp_path / "token").write_text("tok-1")
    portal = FakePortal(bus_address, answer=1)
    kb = RemoteDesktopKeyboard(tmp_path / "token")
    try:
        with pytest.raises(PasteDenied, match="not allowed"):
            kb.send_keys(PASTE_KEYS["ctrl+v"])
    finally:
        kb.close()
    assert portal.keys == []
    assert not (tmp_path / "token").exists()


def test_no_portal_on_bus(bus_address, tmp_path):
    kb = RemoteDesktopKeyboard(tmp_path / "token")
    try:
        with pytest.raises(AppError, match="is not running"):
            kb.send_keys(PASTE_KEYS["ctrl+v"])
    finally:
        kb.close()


def _wait(predicate, timeout=5.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _shortcut(statuses, activations):
    from stt.shortcut import GlobalShortcut

    return GlobalShortcut(on_activate=lambda: activations.append(1), on_status=statuses.append)


def test_shortcut_not_bound_then_one_click_bind(bus_address):
    portal = FakePortal(bus_address)
    statuses, activations = [], []
    sc = _shortcut(statuses, activations)
    sc.start()
    try:
        assert _wait(lambda: statuses)
        assert statuses[0].available and statuses[0].trigger == ""
        assert sc.bind() == "Ctrl+Alt+D"
        assert ("GS.BindShortcuts", "toggle-dictation", "CTRL+ALT+D") in portal.calls
        assert statuses[-1].trigger == "Ctrl+Alt+D"
    finally:
        sc.close()


def test_bound_shortcut_activates_once_and_tracks_release(bus_address):
    portal = FakePortal(bus_address, trigger="Ctrl+Alt+D")
    statuses, activations = [], []
    sc = _shortcut(statuses, activations)
    sc.start()
    try:
        assert _wait(lambda: statuses)
        assert statuses[0].trigger == "Ctrl+Alt+D"
        assert not any(c[0] == "GS.BindShortcuts" for c in portal.calls)  # no dialog at start
        portal.emit("Activated")
        portal.emit("Activated")  # auto-repeat while held: ignored
        portal.emit("Activated", "other-shortcut")  # not ours: ignored
        assert _wait(lambda: activations == [1])
        assert not sc.wait_released(0.05)
        portal.emit("Deactivated")
        assert sc.wait_released(5)
        portal.emit("Activated")
        assert _wait(lambda: activations == [1, 1])
    finally:
        sc.close()


def test_cancelled_bind_reports_error(bus_address):
    FakePortal(bus_address, answer=1)
    statuses, activations = [], []
    sc = _shortcut(statuses, activations)
    sc.start()
    try:
        assert _wait(lambda: statuses)
        with pytest.raises(AppError, match="cancelled"):
            sc.bind()
    finally:
        sc.close()


def test_no_shortcut_portal(bus_address):
    statuses, activations = [], []
    sc = _shortcut(statuses, activations)
    sc.start()
    try:
        assert _wait(lambda: statuses, timeout=30)
        assert not statuses[-1].available
        assert "xdg-desktop-portal) is not running" in statuses[-1].message
        with pytest.raises(AppError, match="is not running"):
            sc.bind()
    finally:
        sc.close()
