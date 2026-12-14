"""Tray icon, notifications and the light/dark setting on Windows (ctypes, no dependency).

Same interface as ``stt/tray.py``. The icon belongs to a hidden window on its own
message-loop thread; the public methods may be called from any thread. Without a taskbar
the icon is not shown until Explorer (re)starts and announces it.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import threading
from collections.abc import Callable
from ctypes import wintypes

from . import APP_NAME, icon

log = logging.getLogger("stt.tray")
MenuItem = tuple[str, str, bool]  # id ("" = separator), label, enabled

WM_NULL, WM_DESTROY, WM_CLOSE, WM_CONTEXTMENU = 0x0000, 0x0002, 0x0010, 0x007B
WM_TRAY, WM_WAKE = 0x8001, 0x8002  # WM_APP + n: icon events, queued calls
NIN_SELECT, NIN_KEYSELECT = 0x0400, 0x0401  # left click, Enter or Space
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 0x01, 0x02, 0x04, 0x10, 0x80
NOTIFYICON_VERSION_4 = 4
NIIF_INFO = 0x1
MF_GRAYED, MF_SEPARATOR = 0x1, 0x800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x80, 0x100
SM_CXSMICON = 49
ICON_VERSION = 0x00030000
CLASS_NAME = "STT.Tray"
PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HANDLE),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HANDLE),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.RegisterWindowMessageW.restype = wintypes.UINT
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    *([ctypes.c_int] * 4),
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.CreateIconFromResourceEx.argtypes = [
    ctypes.c_char_p,
    wintypes.DWORD,
    wintypes.BOOL,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.CreateIconFromResourceEx.restype = wintypes.HANDLE
user32.DestroyIcon.argtypes = [wintypes.HANDLE]
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.TrackPopupMenu.argtypes = [
    wintypes.HMENU,
    wintypes.UINT,
    *([ctypes.c_int] * 3),
    wintypes.HWND,
    wintypes.LPVOID,
]
user32.TrackPopupMenu.restype = ctypes.c_int


def clip(text: str, size: int) -> str:
    """``text`` cut to fit a field of ``size`` UTF-16 units including the final zero."""
    if len(text.encode("utf-16-le")) // 2 < size:
        return text
    cut = text.encode("utf-16-le")[: (size - 2) * 2].decode("utf-16-le", "ignore")
    return cut + "…"


def prefers_dark() -> bool | None:
    """The "app mode" chosen in Windows' colour settings, None = unknown."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PERSONALIZE) as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return None


class WindowsTray:
    def __init__(self, on_command: Callable[[str], None]):
        self.on_command = on_command  # called with a menu item's id on the tray thread
        self.color = icon.BLUE
        self.tooltip = ""
        self.items: list[MenuItem] = []
        self.dark = prefers_dark()
        self.registered = False  # the taskbar shows the icon
        self.ready = threading.Event()  # set once the first attempt has finished
        self._calls: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._hicon: int | None = None
        self._taskbar_created = 0
        self._proc = WNDPROC(self._message)  # kept alive while the window exists

    # ------------------------------------------------------------ any thread

    def start(self) -> None:
        self._thread = threading.Thread(target=self._main, name="stt-tray", daemon=True)
        self._thread.start()

    def set(self, color: tuple[int, int, int], tooltip: str, items: list[MenuItem]) -> None:
        self._soon(lambda: self._apply(color, tooltip, items))

    def notify(self, message: str) -> None:
        self._soon(lambda: self._notify(message))

    def close(self) -> None:
        if self._hwnd is not None and self._thread is not None:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            if self._thread is not threading.current_thread():
                self._thread.join(3)

    def _soon(self, fn: Callable[[], None]) -> None:
        hwnd = self._hwnd
        if hwnd is not None:
            self._calls.put(fn)
            user32.PostMessageW(hwnd, WM_WAKE, 0, 0)

    # ------------------------------------------------------------ tray thread

    def _main(self) -> None:
        instance = kernel32.GetModuleHandleW(None)
        name = f"{CLASS_NAME}.{id(self):x}"
        cls = WNDCLASSW(lpfnWndProc=self._proc, hInstance=instance, lpszClassName=name)
        # A hidden top-level window: message-only windows do not get "TaskbarCreated".
        if user32.RegisterClassW(ctypes.byref(cls)):
            self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            self._hwnd = user32.CreateWindowExW(0, name, APP_NAME, 0, 0, 0, 0, 0, None, None, instance, None)
        if self._hwnd is None:
            reason = ctypes.FormatError(ctypes.get_last_error()).strip()
            log.warning("no tray icon and no notifications: %s", reason)
            self.ready.set()
            return
        self._add()
        self.ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnregisterClassW(name, instance)

    def _message(self, hwnd: int, message: int, wparam: int, lparam: int) -> int:
        try:
            if message == WM_TRAY:
                event = lparam & 0xFFFF
                if event in (NIN_SELECT, NIN_KEYSELECT):
                    self.on_command("settings")
                elif event == WM_CONTEXTMENU:
                    # The screen position, signed: monitors can be left of the primary one.
                    x, y = (ctypes.c_short(wparam >> shift & 0xFFFF).value for shift in (0, 16))
                    self._menu(x, y)
                return 0
            if message == WM_WAKE:
                while not self._calls.empty():
                    self._calls.get()()
                return 0
            if message == self._taskbar_created:  # Explorer (re)started: show the icon again
                self._add()
                return 0
            if message == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if message == WM_DESTROY:
                self._hwnd = None
                self._remove(hwnd)
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("tray event failed")
            return 0
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _data(self, flags: int = 0) -> NOTIFYICONDATAW:
        return NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self._hwnd, uID=1, uFlags=flags)

    def _send(self, action: int, flags: int) -> bool:
        data = self._data(flags | NIF_ICON | NIF_TIP | NIF_SHOWTIP)
        data.uCallbackMessage = WM_TRAY
        data.szTip = clip(f"{APP_NAME}: {self.tooltip}" if self.tooltip else APP_NAME, 128)
        size = user32.GetSystemMetrics(SM_CXSMICON)
        png = icon.png(self.color, size)
        old = self._hicon
        self._hicon = user32.CreateIconFromResourceEx(png, len(png), True, ICON_VERSION, size, size, 0)
        data.hIcon = self._hicon
        done = bool(shell32.Shell_NotifyIconW(action, ctypes.byref(data)))
        if old:
            user32.DestroyIcon(old)
        return done

    def _add(self) -> None:
        # "TaskbarCreated" also comes when the display scale changes; the old icon still
        # exists then and Windows would refuse a second one.
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data()))
        self.registered = self._send(NIM_ADD, NIF_MESSAGE)
        if not self.registered:
            log.warning("no tray icon: the taskbar did not accept it")
            return
        data = self._data()
        data.uVersion = NOTIFYICON_VERSION_4
        shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(data))

    def _remove(self, hwnd: int) -> None:
        data = self._data()
        data.hWnd = hwnd
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
        self.registered = False
        if self._hicon:
            user32.DestroyIcon(self._hicon)
            self._hicon = None

    def _apply(self, color: tuple[int, int, int], tooltip: str, items: list[MenuItem]) -> None:
        changed = (color, tooltip) != (self.color, self.tooltip)
        self.color, self.tooltip, self.items = color, tooltip, items
        if changed and self.registered:
            self._send(NIM_MODIFY, 0)

    def _notify(self, message: str) -> None:
        data = self._data(NIF_INFO)
        data.szInfoTitle, data.szInfo, data.dwInfoFlags = APP_NAME, clip(message, 256), NIIF_INFO
        if not self.registered or not shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data)):
            log.warning("notification failed: the tray icon is not shown")

    def _menu(self, x: int, y: int) -> None:
        items = self.items
        menu = user32.CreatePopupMenu()
        for index, (item_id, label, enabled) in enumerate(items, start=1):
            if item_id:
                user32.AppendMenuW(menu, 0 if enabled else MF_GRAYED, index, label)
            else:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.SetForegroundWindow(self._hwnd)  # else a click elsewhere does not close the menu
        flags = TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD
        chosen = user32.TrackPopupMenu(menu, flags, x, y, 0, self._hwnd, None)
        user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        if chosen:
            self.on_command(items[chosen - 1][0])
