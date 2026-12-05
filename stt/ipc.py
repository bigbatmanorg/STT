"""Single instance per user and the local command channel (`stt toggle` etc.).

Linux: a Unix socket in a private (0700) directory under $XDG_RUNTIME_DIR.
Windows: a named pipe; the pipe's default ACL admits only the same user and
administrators for writing. The lock file is in the user's temp folder.
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from collections.abc import Callable
from multiprocessing.connection import Client, Connection, Listener
from pathlib import Path
from typing import IO

from . import APP_ID, AppError

COMMANDS = ("toggle", "settings", "quit", "ping")
MAX_MESSAGE = 1024


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    user = os.environ.get("USER") or os.environ.get("USERNAME") or str(os.getuid())
    path = Path(base) / APP_ID if os.environ.get("XDG_RUNTIME_DIR") else Path(base) / f"{APP_ID}-{user}"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform != "win32":
        st = path.stat()
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise AppError(f"The runtime directory {path} is not private to this user; remove it.")
    return path


def address() -> tuple[str, str]:
    if sys.platform == "win32":
        user = os.environ.get("USERNAME", "user")
        return rf"\\.\pipe\{APP_ID}-{user}", "AF_PIPE"
    return str(runtime_dir() / "control.sock"), "AF_UNIX"


class InstanceLock:
    """Held for the lifetime of the service process."""

    def __init__(self) -> None:
        self._handle: IO[bytes] | None = None

    def acquire(self) -> bool:
        handle = open(runtime_dir() / "instance.lock", "a+b")  # noqa: SIM115
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle:
            self._handle.close()
            self._handle = None


class CommandServer:
    """Accepts one command per connection; ``handler`` runs on the server thread
    and its return value (a short text) is sent back."""

    def __init__(self, handler: Callable[[str], str]):
        self.handler = handler
        addr, family = address()
        if family == "AF_UNIX":
            Path(addr).unlink(missing_ok=True)  # only the lock holder gets here: stale file
        self._listener = Listener(addr, family=family)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="stt-commands", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn = self._listener.accept()
            except OSError:
                if self._stop.is_set():
                    return
                continue
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: Connection) -> None:
        with conn:
            try:
                if not conn.poll(2):
                    return
                # Plain bytes, never pickle: the peer is not trusted to send objects.
                command = conn.recv_bytes(MAX_MESSAGE).decode("ascii", "replace")
                if command not in COMMANDS:
                    conn.send_bytes(b"unknown command")
                    return
                reply = self.handler(command)
                conn.send_bytes(reply.encode("utf-8")[:MAX_MESSAGE])
            except (OSError, EOFError, ValueError):
                return
            except Exception as exc:  # report to the client instead of killing the thread
                try:
                    conn.send_bytes(f"error: {exc}".encode()[:MAX_MESSAGE])
                except OSError:
                    pass

    def close(self) -> None:
        self._stop.set()
        addr, family = address()
        if family == "AF_PIPE" and self._thread.is_alive():
            # A pending accept holds a listening pipe instance that close() does not
            # reach: a later client would connect to it and get no answer. Wake the
            # accept with one connection; the loop then sees the stop and returns.
            try:
                Client(addr, family=family).close()
            except OSError:
                pass
            self._thread.join(2)
        self._listener.close()
        if family == "AF_UNIX":
            Path(addr).unlink(missing_ok=True)


def send(command: str, timeout: float = 5.0) -> str:
    """Send a command to the running service; AppError when it is not running."""
    if command not in COMMANDS:
        raise AppError(f"Unknown command '{command}'.")
    addr, family = address()
    try:
        conn = Client(addr, family=family)
    except (OSError, EOFError) as exc:
        how = (
            "from the Start menu or with 'stt'"
            if sys.platform == "win32"
            else "with 'stt' or 'systemctl --user start stt'"
        )
        raise AppError(f"STT is not running. Start it {how}.") from exc
    with conn:
        conn.send_bytes(command.encode("ascii"))
        if not conn.poll(timeout):
            raise AppError("STT did not answer in time.")
        try:
            return conn.recv_bytes(MAX_MESSAGE).decode("utf-8", "replace")
        except (OSError, EOFError) as exc:
            raise AppError("STT closed the connection without an answer.") from exc
