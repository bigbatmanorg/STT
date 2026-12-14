"""Windows tray: the real hidden window and message loop; Explorer's side is a fake, so no
icon or notification appears on the desktop."""

import ctypes
import sys
import threading
import types
from ctypes import wintypes

import pytest

from stt import icon

if sys.platform != "win32":
    pytest.skip("Windows API", allow_module_level=True)

from stt import tray_windows as tw

ITEMS = [("toggle", "Start dictation", False), ("", "", False), ("quit", "Quit STT", True)]


class FakeExplorer:
    def __init__(self):
        self.calls, self.accept, self.shown = [], True, False

    def Shell_NotifyIconW(self, action, pointer):  # noqa: N802
        data = ctypes.cast(pointer, ctypes.POINTER(tw.NOTIFYICONDATAW)).contents
        fields = ("uFlags", "uVersion", "szTip", "szInfo", "szInfoTitle", "hIcon", "hWnd")
        self.calls.append((action, types.SimpleNamespace(**{f: getattr(data, f) for f in fields})))
        if action == tw.NIM_DELETE:
            self.shown = False
        elif action == tw.NIM_ADD:
            if self.shown or not self.accept:  # Explorer refuses an icon it already has
                return False
            self.shown = True
        return self.shown

    def of(self, action):
        return [data for kind, data in self.calls if kind == action]


@pytest.fixture
def explorer(monkeypatch):
    fake = FakeExplorer()
    monkeypatch.setattr(tw, "shell32", fake)
    return fake


@pytest.fixture
def tray(explorer):
    commands = []
    made = tw.WindowsTray(commands.append)
    made.commands = commands
    made.start()
    assert made.ready.wait(5)
    yield made
    made.close()


def settle(tray):
    """Wait until the tray thread has handled everything sent so far."""
    done = threading.Event()
    tray._soon(done.set)
    assert done.wait(5)


def send(tray, message, wparam=0, lparam=0):
    """Returns when the tray thread has handled the message."""
    hwnd = wintypes.HWND(tray._hwnd)
    ctypes.windll.user32.SendMessageW(hwnd, message, wintypes.WPARAM(wparam), wintypes.LPARAM(lparam))


def test_icon_tooltip_and_notification(tray, explorer):
    assert tray.registered and explorer.of(tw.NIM_ADD)[0].hIcon
    assert explorer.of(tw.NIM_SETVERSION)[0].uVersion == tw.NOTIFYICON_VERSION_4
    tray.set((220, 40, 40), "Recording…", ITEMS)
    tray.set((220, 40, 40), "Recording…", ITEMS)  # unchanged: nothing sent
    tray.notify("The server answered 500: " + "x" * 400)
    settle(tray)
    changed, note = explorer.of(tw.NIM_MODIFY)
    assert changed.szTip == "STT: Recording…" and changed.hIcon
    assert note.szInfoTitle == "STT" and note.szInfo.startswith("The server answered 500")
    assert len(note.szInfo) == 255 and note.szInfo.endswith("…")


def test_clicks_open_settings_and_the_menu(tray, monkeypatch):
    tray.set(icon.BLUE, "Ready", ITEMS)
    settle(tray)
    shown = []

    def choose(menu, flags, x, y, *rest):
        shown.append((x, y))
        return 3  # "Quit STT"

    monkeypatch.setattr(tw.user32, "TrackPopupMenu", choose)
    monkeypatch.setattr(tw.user32, "SetForegroundWindow", lambda hwnd: True)
    send(tray, tw.WM_TRAY, lparam=tw.NIN_SELECT)
    assert tray.commands == ["settings"]
    send(tray, tw.WM_TRAY, wparam=(700 << 16) | (-20 & 0xFFFF), lparam=tw.WM_CONTEXTMENU)
    assert tray.commands == ["settings", "quit"]
    assert shown == [(-20, 700)]  # a monitor left of the primary one


def test_icon_comes_back_when_explorer_restarts(tray, explorer):
    explorer.shown = False
    send(tray, tray._taskbar_created)
    assert explorer.shown and tray.registered


def test_icon_survives_a_change_of_the_display_scale(tray, explorer):
    send(tray, tray._taskbar_created)  # sent then too, while the icon still exists
    assert explorer.shown and tray.registered


def test_started_before_the_taskbar_exists(explorer):
    explorer.accept = False
    tray = tw.WindowsTray(lambda command: None)
    tray.start()
    assert tray.ready.wait(5) and not tray.registered
    explorer.accept = True
    send(tray, tray._taskbar_created)
    assert tray.registered
    tray.close()


def test_close_removes_the_icon_and_ends_the_thread(tray, explorer):
    hwnd = tray._hwnd
    tray.close()
    assert not tray._thread.is_alive()
    assert explorer.of(tw.NIM_DELETE)[0].hWnd == hwnd
    tray.notify("late")  # ignored, no error
    tray.close()


def test_clip_counts_utf16_units():
    assert tw.clip("short", 64) == "short"
    assert tw.clip("a" * 64, 64) == "a" * 62 + "…"
    cut = tw.clip("😀" * 64, 64)
    assert cut == "😀" * 31 + "…" and len(cut.encode("utf-16-le")) // 2 < 64
