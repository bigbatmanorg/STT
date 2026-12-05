"""Clipboard and paste keystroke for the current desktop session.

Linux Wayland: wl-copy + RemoteDesktop portal. Linux X11: xclip or xsel + xdotool.
Windows is milestone 2 (see specs/SPEC.md).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Protocol

from . import AppError

HELPER_TIMEOUT = 5.0
CLIPBOARD_SETTLE = 0.12
X11_KEYS = {"ctrl+v": "ctrl+v", "ctrl+shift+v": "ctrl+shift+v", "shift+insert": "shift+Insert"}


class Desktop(Protocol):
    def copy(self, text: str) -> None: ...

    def paste(self, keys: str) -> None: ...

    def close(self) -> None: ...


def session_type(env: dict[str, str] | None = None) -> str:
    env = dict(os.environ) if env is None else env
    if sys.platform == "win32":
        return "windows"
    if env.get("WAYLAND_DISPLAY") or env.get("XDG_SESSION_TYPE") == "wayland":
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return "none"


def run_helper(argv: list[str], data: bytes | None = None) -> None:
    """Run a short helper (no shell) with a timeout; raise AppError on any failure.

    No pipes for output: wl-copy and xclip fork a child that keeps the selection
    and inherits stdout/stderr, so waiting for EOF on a pipe would hang until
    the timeout. stderr goes to a temporary file instead (kept for the message).
    """
    exe = shutil.which(argv[0])
    if exe is None:
        raise AppError(f"'{argv[0]}' is not installed. Install it with your package manager.")
    with tempfile.TemporaryFile() as errors:
        try:
            result = subprocess.run(
                [exe, *argv[1:]],
                input=data,
                stdin=None if data is not None else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                timeout=HELPER_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AppError(f"'{argv[0]}' did not finish within {HELPER_TIMEOUT:.0f} s.") from exc
        except OSError as exc:
            raise AppError(f"'{argv[0]}' could not be started: {exc.strerror}.") from exc
        if result.returncode != 0:
            errors.seek(0)
            err = errors.read(400).decode("utf-8", "replace").strip()[:200]
            raise AppError(f"'{argv[0]}' failed (exit {result.returncode}){': ' + err if err else ''}.")


class WaylandDesktop:
    def __init__(self, token_path: Path):
        from .portal import RemoteDesktopKeyboard

        self.keyboard = RemoteDesktopKeyboard(token_path)

    def copy(self, text: str) -> None:
        run_helper(["wl-copy", "--type", "text/plain;charset=utf-8"], text.encode("utf-8"))

    def paste(self, keys: str) -> None:
        from .portal import PASTE_KEYS

        # Let the compositor publish the new clipboard owner before the target
        # app reads it (value from the earlier dictation4me-lite project).
        time.sleep(CLIPBOARD_SETTLE)
        self.keyboard.send_keys(PASTE_KEYS[keys])

    def close(self) -> None:
        self.keyboard.close()


class X11Desktop:
    def copy(self, text: str) -> None:
        data = text.encode("utf-8")
        if shutil.which("xclip"):
            run_helper(["xclip", "-selection", "clipboard", "-in"], data)
        elif shutil.which("xsel"):
            run_helper(["xsel", "--clipboard", "--input"], data)
        else:
            raise AppError("Neither 'xclip' nor 'xsel' is installed; install one to use the clipboard.")

    def paste(self, keys: str) -> None:
        # --clearmodifiers releases keys the user still holds from the shortcut.
        run_helper(["xdotool", "key", "--clearmodifiers", X11_KEYS[keys]])

    def close(self) -> None:
        pass


def create(token_path: Path) -> Desktop:
    session = session_type()
    if session == "wayland":
        return WaylandDesktop(token_path)
    if session == "x11":
        return X11Desktop()
    if session == "windows":
        raise AppError("Clipboard and paste on Windows are not implemented yet (milestone 2).")
    raise AppError("No graphical session was found (WAYLAND_DISPLAY and DISPLAY are not set).")
