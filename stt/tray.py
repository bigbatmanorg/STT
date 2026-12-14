"""Tray icon, notifications and the desktop's light/dark setting over the session bus.

The tray icon is a StatusNotifierItem (KDE Plasma; GNOME with the AppIndicator
extension) with a DBusMenu. The icon is sent as pixels, so no icon files are needed.
Everything runs on one private event-loop thread; the public methods may be called
from any thread. Without a tray host the item is simply not shown: the shortcut,
``stt settings`` and ``stt quit`` still work.
"""

# No "from __future__ import annotations": dbus-fast reads D-Bus signatures from them.

import asyncio
import logging
import threading
from collections.abc import Callable
from typing import Any

from . import APP_ID, APP_NAME, icon

log = logging.getLogger("stt.tray")

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
PORTAL = "org.freedesktop.portal.Desktop"
ICON_SIZES = (16, 22, 24, 32, 48, 64)
MenuItem = tuple[str, str, bool]  # id ("" = separator), label, enabled


def menu_layout(items: list[MenuItem]) -> list[Any]:
    """The DBusMenu layout (root with one level of children) for ``items``."""
    from dbus_fast import Variant

    children = []
    for index, (item_id, label, enabled) in enumerate(items, start=1):
        if not item_id:
            props = {"type": Variant("s", "separator")}
        else:
            props = {"label": Variant("s", label), "enabled": Variant("b", enabled)}
        children.append(Variant("(ia{sv}av)", [index, props, []]))
    return [0, {"children-display": Variant("s", "submenu")}, children]


def _interfaces(tray: "Tray") -> tuple[Any, Any]:
    from dbus_fast import PropertyAccess, Variant
    from dbus_fast.service import ServiceInterface, dbus_property, method, signal

    read = PropertyAccess.READ

    class Item(ServiceInterface):
        def __init__(self) -> None:
            super().__init__("org.kde.StatusNotifierItem")

        @dbus_property(read)
        def Category(self) -> "s":  # noqa: N802
            return "ApplicationStatus"

        @dbus_property(read)
        def Id(self) -> "s":  # noqa: N802
            return APP_ID

        @dbus_property(read)
        def Title(self) -> "s":  # noqa: N802
            return APP_NAME

        @dbus_property(read)
        def Status(self) -> "s":  # noqa: N802
            return "Active"

        @dbus_property(read)
        def IconName(self) -> "s":  # noqa: N802
            return ""

        @dbus_property(read)
        def IconPixmap(self) -> "a(iiay)":  # noqa: N802
            return [[size, size, icon.argb(tray.color, size)] for size in ICON_SIZES]

        @dbus_property(read)
        def ToolTip(self) -> "(sa(iiay)ss)":  # noqa: N802
            return ["", [], APP_NAME, tray.tooltip]

        @dbus_property(read)
        def ItemIsMenu(self) -> "b":  # noqa: N802
            return False

        @dbus_property(read)
        def Menu(self) -> "o":  # noqa: N802
            return MENU_PATH

        @method()
        def Activate(self, x: "i", y: "i"):  # noqa: N802
            tray.on_command("settings")

        @method()
        def SecondaryActivate(self, x: "i", y: "i"):  # noqa: N802
            tray.on_command("toggle")

        @method()
        def ContextMenu(self, x: "i", y: "i"):  # noqa: N802
            pass

        @method()
        def Scroll(self, delta: "i", orientation: "s"):  # noqa: N802
            pass

        @signal()
        def NewIcon(self):  # noqa: N802
            pass

        @signal()
        def NewToolTip(self):  # noqa: N802
            pass

    class Menu(ServiceInterface):
        def __init__(self) -> None:
            super().__init__("com.canonical.dbusmenu")

        @dbus_property(read)
        def Version(self) -> "u":  # noqa: N802
            return 3

        @dbus_property(read)
        def Status(self) -> "s":  # noqa: N802
            return "normal"

        @dbus_property(read)
        def TextDirection(self) -> "s":  # noqa: N802
            return "ltr"

        @method()
        def GetLayout(self, parent: "i", depth: "i", names: "as") -> "u(ia{sv}av)":  # noqa: N802
            return [tray.revision, menu_layout(tray.items)]

        @method()
        def GetGroupProperties(self, ids: "ai", names: "as") -> "a(ia{sv})":  # noqa: N802
            children = menu_layout(tray.items)[2]
            return [[c.value[0], c.value[1]] for c in children if not ids or c.value[0] in ids]

        @method()
        def GetProperty(self, item: "i", name: "s") -> "v":  # noqa: N802
            for child in menu_layout(tray.items)[2]:
                if child.value[0] == item and name in child.value[1]:
                    return child.value[1][name]
            return Variant("s", "")

        @method()
        def Event(self, item: "i", event: "s", data: "v", timestamp: "u"):  # noqa: N802
            if event == "clicked":
                tray.clicked(item)

        @method()
        def EventGroup(self, events: "a(isvu)") -> "ai":  # noqa: N802
            for item, event, _data, _time in events:
                if event == "clicked":
                    tray.clicked(item)
            return []

        @method()
        def AboutToShow(self, item: "i") -> "b":  # noqa: N802
            return False

        @method()
        def AboutToShowGroup(self, ids: "ai") -> "aiai":  # noqa: N802
            return [[], []]

        @signal()
        def LayoutUpdated(self, revision: "u", parent: "i") -> "ui":  # noqa: N802
            return [revision, parent]

    return Item(), Menu()


class Tray:
    def __init__(self, on_command: Callable[[str], None], bus_address: str | None = None):
        self.on_command = on_command  # called with a menu item's id on the bus thread
        self.bus_address = bus_address
        self.color = icon.BLUE
        self.tooltip = ""
        self.items: list[MenuItem] = []
        self.revision = 1
        self.dark: bool | None = None  # the desktop's colour scheme, None = unknown
        self.registered = False
        self.ready = threading.Event()  # set once connecting has finished (or failed)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._bus: Any = None
        self._item: Any = None
        self._menu: Any = None

    def clicked(self, index: int) -> None:
        if 1 <= index <= len(self.items) and self.items[index - 1][0] and self.items[index - 1][2]:
            self.on_command(self.items[index - 1][0])

    # ------------------------------------------------------------ any thread

    def start(self) -> None:
        threading.Thread(target=self._main, name="stt-tray", daemon=True).start()

    def set(self, color: tuple[int, int, int], tooltip: str, items: list[MenuItem]) -> None:
        self._soon(lambda: self._apply(color, tooltip, items))

    def notify(self, message: str) -> None:
        self._soon(lambda: asyncio.ensure_future(self._notify(message)))

    def close(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)

    def _soon(self, fn: Callable[[], Any]) -> None:
        loop = self._loop
        if loop is not None and loop.is_running() and self._bus is not None:
            loop.call_soon_threadsafe(fn)

    # ------------------------------------------------------------ bus thread

    def _main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._connect())
        except Exception as exc:
            log.warning("no session bus: no tray icon and no notifications (%s)", exc)
            self.ready.set()
            return
        self.ready.set()
        loop.run_forever()
        if self._bus is not None:
            self._bus.disconnect()

    async def _connect(self) -> None:
        from dbus_fast import Message
        from dbus_fast.aio import MessageBus

        bus = await MessageBus(bus_address=self.bus_address).connect()
        self._item, self._menu = _interfaces(self)
        bus.export(ITEM_PATH, self._item)
        bus.export(MENU_PATH, self._menu)
        self.dark = await self._read_dark(bus)
        await bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[f"type='signal',member='NameOwnerChanged',arg0='{WATCHER}'"],
            )
        )

        def watcher_changed(msg: Any) -> None:
            # The tray host restarted (e.g. plasmashell): show the icon again.
            if msg.member == "NameOwnerChanged" and msg.body and msg.body[0] == WATCHER and msg.body[2]:
                asyncio.ensure_future(self._register())

        bus.add_message_handler(watcher_changed)
        self._bus = bus
        await self._register()

    async def _call(self, bus: Any, **message: Any) -> Any:
        from dbus_fast import Message, MessageType

        reply = await asyncio.wait_for(bus.call(Message(**message)), 3)
        if reply is None or reply.message_type is MessageType.ERROR:
            raise RuntimeError(reply.body[0] if reply is not None and reply.body else "no reply")
        return reply.body

    async def _read_dark(self, bus: Any) -> bool | None:
        try:
            body = await self._call(
                bus,
                destination=PORTAL,
                path="/org/freedesktop/portal/desktop",
                interface="org.freedesktop.portal.Settings",
                member="Read",
                signature="ss",
                body=["org.freedesktop.appearance", "color-scheme"],
            )
        except Exception:
            return None
        value = body[0]
        while hasattr(value, "value"):  # Read wraps the value in two variants
            value = value.value
        return value == 1 if isinstance(value, int) else None

    async def _register(self) -> None:
        try:
            await self._call(
                self._bus,
                destination=WATCHER,
                path="/StatusNotifierWatcher",
                interface=WATCHER,
                member="RegisterStatusNotifierItem",
                signature="s",
                body=[self._bus.unique_name],
            )
            self.registered = True
        except Exception as exc:
            self.registered = False
            log.warning("no tray icon: the desktop has no tray service (%s)", exc)

    def _apply(self, color: tuple[int, int, int], tooltip: str, items: list[MenuItem]) -> None:
        if color != self.color:
            self.color = color
            self._item.NewIcon()
        if tooltip != self.tooltip:
            self.tooltip = tooltip
            self._item.NewToolTip()
        if items != self.items:
            self.items = items
            self.revision += 1
            self._menu.LayoutUpdated(self.revision, 0)

    async def _notify(self, message: str) -> None:
        from dbus_fast import Variant

        try:
            await self._call(
                self._bus,
                destination="org.freedesktop.Notifications",
                path="/org/freedesktop/Notifications",
                interface="org.freedesktop.Notifications",
                member="Notify",
                signature="susssasa{sv}i",
                body=[APP_NAME, 0, "", APP_NAME, message, [], {"desktop-entry": Variant("s", APP_ID)}, -1],
            )
        except Exception as exc:
            log.warning("notification failed: %s", exc)
