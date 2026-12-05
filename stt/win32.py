"""Windows: clipboard, paste keystroke, global hotkey and message box (ctypes, user32).

Imported only on Windows (``ctypes.WinDLL`` does not exist elsewhere).
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

from . import AppError

log = logging.getLogger("stt.win32")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
MAPVK_VK_TO_VSC = 0
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
MB_OK, MB_ICONWARNING = 0x0, 0x30
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN, VK_INSERT = 0x10, 0x11, 0x12, 0x5B, 0x5C, 0x2D
EXTENDED_KEYS = {VK_INSERT}
PASTE_KEYS = {
    "ctrl+v": [VK_CONTROL, ord("V")],
    "ctrl+shift+v": [VK_CONTROL, VK_SHIFT, ord("V")],
    "shift+insert": [VK_SHIFT, VK_INSERT],
}
MODIFIER_KEYS = (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)
OPEN_CLIPBOARD_TRIES = 20  # another program may hold the clipboard for a moment
OPEN_CLIPBOARD_PAUSE = 0.05

ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.restype = wintypes.BOOL
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.restype = wintypes.HGLOBAL
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]


def _error(what: str) -> AppError:
    return AppError(f"{what} failed: {ctypes.FormatError(ctypes.get_last_error()).strip()}")


# ------------------------------------------------------------------ clipboard


def _open_clipboard() -> None:
    for _ in range(OPEN_CLIPBOARD_TRIES):
        if user32.OpenClipboard(None):
            return
        time.sleep(OPEN_CLIPBOARD_PAUSE)
    raise AppError("The clipboard is in use by another program; try again.")


def set_clipboard(text: str) -> None:
    data = (text + "\0").encode("utf-16-le")
    _open_clipboard()
    try:
        if not user32.EmptyClipboard():
            raise _error("Emptying the clipboard")
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            raise _error("Allocating clipboard memory")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            raise _error("Locking clipboard memory")
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)  # still ours: the clipboard did not take it
            raise _error("Setting the clipboard")
    finally:
        user32.CloseClipboard()


def get_clipboard() -> str:
    """The clipboard's text ('' when it holds none)."""
    _open_clipboard()
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise _error("Locking clipboard memory")
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


# ------------------------------------------------------------------ keys


def _key(vk: int, up: bool) -> INPUT:
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_KEYS else 0)
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    return INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


def key_events(keys: list[int]) -> list[INPUT]:
    """Press the keys in order, release them in reverse order."""
    return [_key(vk, False) for vk in keys] + [_key(vk, True) for vk in reversed(keys)]


def send_keys(keys: list[int]) -> None:
    events = key_events(keys)
    array = (INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), array, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise _error("Sending the paste keys")


def keys_down(keys: tuple[int, ...]) -> list[int]:
    return [vk for vk in keys if user32.GetAsyncKeyState(vk) & 0x8000]


def wait_keys_released(keys: tuple[int, ...], timeout: float, poll: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while keys_down(keys):
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)
    return True


def message_box(title: str, text: str) -> None:
    user32.MessageBoxW(None, text, title, MB_OK | MB_ICONWARNING)


# ------------------------------------------------------------------ hotkey


class Hotkey:
    """A global hotkey (``RegisterHotKey``) on its own message-loop thread.

    ``on_press`` runs on that thread; MOD_NOREPEAT suppresses auto-repeat.
    """

    HOTKEY_ID = 1

    def __init__(self, modifiers: int, vk: int, on_press: Callable[[], None]):
        self.modifiers, self.vk, self.on_press = modifiers, vk, on_press
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self.error = ""  # why registration failed ('' = registered)

    def start(self, timeout: float = 5.0) -> bool:
        """Register on a new thread; True when the hotkey is registered."""
        self._thread = threading.Thread(target=self._run, name="stt-hotkey", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self.error = "The hotkey thread did not start."
        return not self.error

    def _run(self) -> None:
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # create the thread's queue
        self._thread_id = kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, self.HOTKEY_ID, self.modifiers | MOD_NOREPEAT, self.vk):
            code = ctypes.get_last_error()
            self.error = (
                "Another program already uses this key combination."
                if code == ERROR_HOTKEY_ALREADY_REGISTERED
                else ctypes.FormatError(code).strip()
            )
            self._ready.set()
            return
        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    try:
                        self.on_press()
                    except Exception:
                        log.exception("hotkey handler failed")
        finally:
            user32.UnregisterHotKey(None, self.HOTKEY_ID)

    def close(self) -> None:
        if self._thread is not None and self._thread.is_alive() and self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(3)
