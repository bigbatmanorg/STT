"""Tray icon on a private dbus-daemon with a fake tray host (StatusNotifierWatcher)."""

import asyncio
import shutil
import threading

import pytest

pytest.importorskip("dbus_fast")
if shutil.which("dbus-daemon") is None:
    pytest.skip("dbus-daemon is not installed", allow_module_level=True)

from dbus_fast import Message, MessageType, Variant  # noqa: E402
from dbus_fast.aio import MessageBus  # noqa: E402
from dbus_fast.service import ServiceInterface, method  # noqa: E402

from stt import icon  # noqa: E402
from stt.tray import ICON_SIZES, ITEM_PATH, MENU_PATH, WATCHER, Tray, menu_layout  # noqa: E402

ITEMS = [
    ("toggle", "Start dictation", True),
    ("busy", "Transcribing…", False),
    ("", "", False),
    ("quit", "Quit", True),
]


def test_menu_layout_has_labels_and_a_separator():
    root, props, children = menu_layout(ITEMS)
    assert root == 0 and len(children) == 4
    assert children[0].value[0] == 1 and children[0].value[1]["label"].value == "Start dictation"
    assert children[1].value[1]["enabled"].value is False
    assert children[2].value[1]["type"].value == "separator"


class Host:
    """The tray host and a client that reads the item as Plasma does."""

    def __init__(self, address):
        self.address = address
        self.registered = []
        self.signals = []
        self.notes = []
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()
        threading.Thread(target=self._run, args=(ready,), daemon=True).start()
        assert ready.wait(5)

    def _run(self, ready):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._serve())
        ready.set()
        self.loop.run_forever()

    async def _serve(self):
        host = self
        self.bus = bus = await MessageBus(bus_address=self.address).connect()

        class Watcher(ServiceInterface):
            def __init__(self):
                super().__init__(WATCHER)

            @method()
            def RegisterStatusNotifierItem(self, service: "s"):  # noqa: N802
                host.registered.append(service)

        class Notes(ServiceInterface):
            def __init__(self):
                super().__init__("org.freedesktop.Notifications")

            @method()
            def Notify(
                self,
                app: "s",
                replaces: "u",
                icon: "s",
                summary: "s",
                body: "s",
                actions: "as",
                hints: "a{sv}",
                timeout: "i",
            ) -> "u":  # noqa: N802, E501
                host.notes.append((summary, body, hints["desktop-entry"].value))
                return 1

        bus.export("/StatusNotifierWatcher", Watcher())
        bus.export("/org/freedesktop/Notifications", Notes())
        await bus.request_name(WATCHER)
        await bus.request_name("org.freedesktop.Notifications")
        await bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=["type='signal'"],
            )
        )
        bus.add_message_handler(
            lambda m: (
                host.signals.append((m.member, m.body)) if m.message_type is MessageType.SIGNAL else None
            )
        )

    def call(self, path, interface, member, signature="", body=()):
        async def go():
            return await self.bus.call(
                Message(
                    destination=self.registered[0],
                    path=path,
                    interface=interface,
                    member=member,
                    signature=signature,
                    body=list(body),
                )
            )

        reply = asyncio.run_coroutine_threadsafe(go(), self.loop).result(5)
        assert reply.message_type is MessageType.METHOD_RETURN, reply.body
        return reply.body

    def get(self, path, interface, name):
        props = "org.freedesktop.DBus.Properties"
        return self.call(path, props, "Get", "ss", [interface, name])[0].value


def wait_for(condition, timeout=5.0):
    done = threading.Event()
    for _ in range(int(timeout / 0.02)):
        if condition():
            return True
        done.wait(0.02)
    return False


def test_tray_registers_serves_the_menu_and_reports_clicks(bus_address):
    host = Host(bus_address)
    commands = []
    tray = Tray(commands.append, bus_address=bus_address)
    tray.start()
    try:
        assert tray.ready.wait(5) and tray.registered and len(host.registered) == 1
        assert tray.dark is None  # no settings portal on this bus
        tray.set((220, 40, 40), "Recording…", ITEMS)
        assert wait_for(lambda: any(m == "LayoutUpdated" for m, _ in host.signals))
        assert any(m == "NewIcon" for m, _ in host.signals) and any(
            m == "NewToolTip" for m, _ in host.signals
        )

        item = "org.kde.StatusNotifierItem"
        pixmaps = host.get(ITEM_PATH, item, "IconPixmap")
        assert [(w, h) for w, h, _ in pixmaps] == [(s, s) for s in ICON_SIZES]
        assert bytes(pixmaps[0][2]) == icon.argb((220, 40, 40), 16)
        assert host.get(ITEM_PATH, item, "ToolTip")[3] == "Recording…"
        assert host.get(ITEM_PATH, item, "Menu") == MENU_PATH

        menu = "com.canonical.dbusmenu"
        revision, layout = host.call(MENU_PATH, menu, "GetLayout", "iias", [0, -1, []])
        assert revision == tray.revision and [c.value[0] for c in layout[2]] == [1, 2, 3, 4]
        props = host.call(MENU_PATH, menu, "GetGroupProperties", "aias", [[4], []])[0]
        assert props[0][0] == 4 and props[0][1]["label"].value == "Quit"

        click = Variant("s", "")
        host.call(MENU_PATH, menu, "Event", "isvu", [1, "clicked", click, 0])
        host.call(MENU_PATH, menu, "Event", "isvu", [2, "clicked", click, 0])  # disabled
        host.call(MENU_PATH, menu, "Event", "isvu", [3, "clicked", click, 0])  # separator
        host.call(MENU_PATH, menu, "Event", "isvu", [4, "hovered", click, 0])
        host.call(ITEM_PATH, item, "Activate", "ii", [0, 0])
        assert commands == ["toggle", "settings"]

        tray.notify("The recording was too short")
        assert wait_for(lambda: host.notes)
        assert host.notes == [("STT", "The recording was too short", "io.github.bigbatmanorg.stt")]
    finally:
        tray.close()


def test_without_a_tray_host_the_service_still_starts(bus_address):
    tray = Tray(lambda command: None, bus_address=bus_address)
    tray.start()
    try:
        assert tray.ready.wait(5) and not tray.registered
        tray.set((1, 2, 3), "x", ITEMS)  # no error without a host
    finally:
        tray.close()
