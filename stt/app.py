"""STT service: tray icon, settings window, status window and the command channel.

Run:     uv run stt                 start the service (or open Settings if it runs)
         uv run stt toggle          start / stop dictation (bind this to a shortcut)
         uv run stt install         start at sign-in (Linux: systemd unit; Windows: Run key)

The windows are Tk and live on the main thread. Everything else (recorder, engines,
shortcut, tray, command socket) runs on its own threads and reaches the windows only
through ``Service.ui``: a queue, and a pipe that wakes the Tk loop to empty it.
"""

from __future__ import annotations

import argparse
import logging
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import APP_ID, APP_NAME, VERSION, AppError, icon, ipc, theme
from .config import Config, ConfigStore, validate
from .controller import DELIVERING, LISTENING, STARTING, Controller, State
from .engines import DownloadStatus, Engines, ModelDownload
from .models import ModelManager
from .overlay import TRANSCRIBING, Overlay, display_scale
from .paths import AppPaths
from .recorder import Recorder
from .settings import SettingsWindow
from .shortcut import GlobalShortcut, ShortcutStatus, WindowsShortcut

log = logging.getLogger("stt")

PUMP_MS = 20  # Windows only: how often the Tk loop looks for queued calls
ICON_COLORS = {
    "idle": icon.BLUE,
    STARTING: (120, 126, 136),  # gray: microphone opening, do not speak yet
    LISTENING: (220, 40, 40),  # red: speak now
    TRANSCRIBING: (204, 122, 0),  # amber
}
TOGGLE_LABEL = {
    State.IDLE: "Start dictation",
    State.RECORDING: "Stop and transcribe",
    State.TRANSCRIBING: "Transcribing…",
}


def models_dir(paths: AppPaths) -> Path:
    """Linux: the data folder. Windows: %LOCALAPPDATA%\\<id>\\models, because the data
    folder is in the roaming profile, which must not carry a 1.4 GB model."""
    if sys.platform == "win32":
        return paths.location("cache").parent / "models"
    return paths.data_dir / "models"


class Service:
    def __init__(self) -> None:
        from .transcribe import transcribe

        self.paths = AppPaths(APP_ID)
        self.store = ConfigStore(self.paths.config_dir / "config.json")
        self.models = ModelManager(models_dir(self.paths))
        self.models.cleanup()  # staging left by an interrupted install
        self.engines = Engines(self.models, remote=transcribe)
        self._calls: queue.SimpleQueue[Callable[[], Any]] = queue.SimpleQueue()
        self._wake: tuple[int, int] | None = None  # pipe (read, write) while running
        self._stop_requested = False
        self._desktop: Any = None
        self._desktop_lock = threading.Lock()
        self.window: SettingsWindow | None = None
        self.icon = "idle"
        self.shortcut_text = "Connecting to the desktop…"
        self.download = ModelDownload(self.models, self.on_model_status)
        self.model_status = self.download.status()
        self.status = self.readiness()
        self.recorder = Recorder()
        self.recorder.microphone = self.store.get().microphone

        self.tray: Any = None
        if sys.platform == "linux":
            from .tray import Tray

            self.tray = Tray(self.handle)
        elif sys.platform == "win32":
            from . import win32
            from .tray_windows import WindowsTray

            win32.enable_dpi_awareness()  # before the first window (the tray has one)
            self.tray = WindowsTray(self.handle)
        if self.tray is not None:
            self.tray.start()
            self.tray.ready.wait(3)  # also tells light or dark
        try:
            # The class name is what the desktop matches with the installed menu entry.
            self.root = tk.Tk(className=APP_ID)
        except tk.TclError as exc:
            raise AppError(
                f"Cannot open a window ({exc}). On Wayland STT needs XWayland (the DISPLAY variable)."
            ) from exc
        self.root.withdraw()
        self.scale = display_scale(os.environ)
        self.window_icons = [
            tk.PhotoImage(master=self.root, data=icon.png(icon.BLUE, size)) for size in icon.WINDOW_SIZES
        ]
        self.root.iconphoto(True, *self.window_icons)  # True: for every window
        dark = bool(self.tray is not None and self.tray.dark)
        self.palette = theme.DARK if dark else theme.LIGHT
        self.fonts = theme.apply(self.root, self.palette, self.scale)
        self.overlay = Overlay(self.root, self.recorder.levels, self.scale)

        self.shortcut: GlobalShortcut | WindowsShortcut | None = None
        if sys.platform == "linux":
            self.shortcut = GlobalShortcut(on_activate=self.on_shortcut, on_status=self.on_shortcut_status)
        elif sys.platform == "win32":
            self.shortcut = WindowsShortcut(
                on_activate=self.on_shortcut, on_status=self.on_shortcut_status, keys=self.store.get().hotkey
            )
        self.controller = Controller(
            recorder=self.recorder,
            transcribe=self.engines.transcribe,
            desktop=self.desktop,
            config=self.store.get,
            on_state=self.on_state,
            notify=self.notify,
            wait_released=self.shortcut.wait_released if self.shortcut else lambda timeout: True,
            open_stream=self.engines.open_stream,
            on_text=self.on_live_text,
        )
        self.window = SettingsWindow(self, self.root, self.palette, self.scale)

    # ---------------------------------------------------------------- threads -> Tk

    def ui(self, fn: Callable[[], Any]) -> None:
        """Run ``fn`` on the Tk thread soon (callable from any thread)."""
        self._calls.put(fn)
        if self._wake is not None:
            try:
                os.write(self._wake[1], b"\0")
            except BlockingIOError:
                pass  # full: the loop is going to wake up anyway

    def _start_pump(self) -> None:
        if sys.platform == "win32":  # Tk cannot watch a pipe there
            self._poll()
            return
        self._wake = os.pipe()
        for fd in self._wake:
            os.set_blocking(fd, False)
        signal.set_wakeup_fd(self._wake[1], warn_on_full_buffer=False)  # SIGTERM wakes it too
        self.root.createfilehandler(self._wake[0], tk.READABLE, self._woken)
        self._pump()  # what was queued before the pipe existed

    def _woken(self, fd: int, mask: int) -> None:
        os.read(fd, 4096)  # before emptying the queue, so no call is missed
        self._pump()

    def _poll(self) -> None:
        self._pump()
        self.root.after(PUMP_MS, self._poll)

    def _pump(self) -> None:
        while True:
            try:
                fn = self._calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.exception("window update failed")

    # ---------------------------------------------------------------- events (any thread)

    def on_shortcut(self) -> None:
        threading.Thread(target=self.controller.toggle, name="stt-toggle", daemon=True).start()

    def on_shortcut_status(self, status: ShortcutStatus) -> None:
        log.info("shortcut: available=%s trigger=%r %s", status.available, status.trigger, status.message)
        if not status.available:
            text = f"Global shortcut unavailable: {status.message}"
        elif status.trigger:
            text = f"Current shortcut: {status.trigger}"
        else:
            text = f"Shortcut: {status.message or 'not set up yet'}"
        self.ui(lambda: self._set_shortcut_text(text))

    def desktop(self) -> Any:
        from .desktop import create

        with self._desktop_lock:
            if self._desktop is None:
                self._desktop = create(self.paths.config_dir / "remote-desktop.token")
            return self._desktop

    def notify(self, message: str) -> None:
        log.info("notify: %s", message)
        if self.tray is not None:
            self.tray.notify(message)

    def on_state(self, state: State, message: str) -> None:
        self.ui(lambda: self._show_state(state, message))

    def on_live_text(self, text: str) -> None:
        self.ui(lambda: self.overlay.set_text(text))

    def on_model_status(self, status: DownloadStatus) -> None:
        self.ui(lambda: self._set_model_status(status))

    def handle(self, command: str) -> str:
        """A command from ``stt <command>`` or the tray menu."""
        if command == "toggle":
            self.controller.toggle()
            return self.controller.state.value
        if command == "settings":
            self.ui(self.show_settings)
            return "ok"
        if command == "quit":
            self.stop()
            return "ok"
        return "pong"

    def stop(self) -> None:
        """Quit (tray, Settings, ``stt quit``, SIGTERM)."""
        self._stop_requested = True
        self.ui(self.root.quit)

    # ---------------------------------------------------------------- Tk thread

    def readiness(self) -> str:
        cfg = self.store.get()
        if validate(cfg):
            return "Not set up: fill in the settings"
        if cfg.source == "local" and not self.models.installed():
            return "Not set up: download the local model"
        return "Ready"

    def _show_state(self, state: State, message: str) -> None:
        if state is State.RECORDING:
            self.icon = LISTENING if message == LISTENING else STARTING
            text = (
                "Recording… press the shortcut again to stop"
                if message == LISTENING
                else "Opening the microphone…"
            )
            self.overlay.show(self.icon, live=self.store.get().realtime)
        elif state is State.TRANSCRIBING:
            self.icon = TRANSCRIBING
            text = "Pasting…" if message == DELIVERING else "Transcribing…"
            if message == DELIVERING:
                self.overlay.hide()
            else:
                self.overlay.show(TRANSCRIBING, live=self.store.get().realtime)
        else:
            self.icon, text = "idle", message or self.readiness()
            self.overlay.hide()
        self._set_status(text)

    def _set_status(self, text: str) -> None:
        self.status = text
        if self.window is not None:
            self.window.set_status(text)
        self.update_tray()

    def _set_shortcut_text(self, text: str) -> None:
        self.shortcut_text = text
        if self.window is not None:
            self.window.set_shortcut(text)

    def _set_model_status(self, status: DownloadStatus) -> None:
        self.model_status = status
        if self.window is not None:
            self.window.set_model(status)
        if status.state in ("installed", "missing"):  # finished or removed
            if status.state == "installed":
                self.engines.prepare(self.store.get())
            if self.controller.state is State.IDLE:
                self._set_status(self.readiness())

    def remove_model(self) -> None:
        try:
            self.download.remove()
            self.engines.local.unload()
        except AppError as exc:
            self._set_model_status(DownloadStatus("failed", 0.0, str(exc)))

    def settings_changed(self, cfg: Config) -> None:
        self.recorder.microphone = cfg.microphone
        self.engines.prepare(cfg)
        if self.controller.state is State.IDLE:
            self._show_state(State.IDLE, "")

    def update_tray(self) -> None:
        if self.tray is None:
            return
        state = self.controller.state
        self.tray.set(
            ICON_COLORS[self.icon],
            self.status,
            [
                ("toggle", TOGGLE_LABEL[state], state is not State.TRANSCRIBING),
                ("settings", "Settings…", True),
                ("", "", False),
                ("quit", f"Quit {APP_NAME}", True),
            ],
        )

    def show_settings(self) -> None:
        if self.window is not None:
            self.window.show()

    # ---------------------------------------------------------------- run

    def run(self) -> int:
        server = ipc.CommandServer(self.handle)
        try:
            server.start()
            self.update_tray()
            if self.shortcut is not None:
                self.shortcut.start()
            self.engines.prepare(self.store.get())
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: self.stop())
            if self.readiness() != "Ready":
                self.show_settings()
            self._start_pump()
            self.root.mainloop()
        finally:
            server.close()
            if self.shortcut is not None:
                self.shortcut.close()
            self.controller.shutdown()
            self.download.cancel()
            self.download.wait(10)  # the .part file stays complete up to its last write
            if self._desktop is not None:
                self._desktop.close()
            if self.tray is not None:
                self.tray.close()
        return 0


def windowless() -> bool:
    """Started without a console to read: pythonw.exe (Start menu, sign-in, ``stt install``,
    which also points its output at NUL) or no stderr at all."""
    if sys.stderr is None:
        return True
    return sys.platform == "win32" and Path(sys.executable).name.lower() == "pythonw.exe"


def notify_outside(message: str) -> None:
    """Show a message when no service is running (the shortcut has no terminal)."""
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    if sys.platform == "win32":
        if windowless():
            from .win32 import message_box

            message_box(APP_NAME, message)
        return
    exe = shutil.which("notify-send") if sys.platform == "linux" else None
    if exe:
        subprocess.run([exe, "--app-name", APP_NAME, APP_NAME, message], check=False, timeout=5)


LOG_BYTES = 1_000_000


def setup_logging() -> None:
    """To stderr; when windowless (pythonw.exe on Windows) to ``<log dir>/stt.log``."""
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    if not windowless():
        logging.basicConfig(level=logging.INFO, format=fmt)
        return
    from logging.handlers import RotatingFileHandler

    folder = AppPaths(APP_ID).location("log")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            folder / "stt.log", maxBytes=LOG_BYTES, backupCount=1, encoding="utf-8"
        )
    except OSError:
        handler = logging.NullHandler()
    handler.setFormatter(logging.Formatter(fmt))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stt", description="Push-to-talk dictation.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="start the service (default)")
    sub.add_parser("toggle", help="start or stop dictation in the running service")
    sub.add_parser("settings", help="open the settings window of the running service")
    sub.add_parser("quit", help="stop the running service")
    inst = sub.add_parser(
        "install", help="start at sign-in: systemd user service (Linux), Run key + Start menu (Windows)"
    )
    inst.add_argument("--no-enable", action="store_true", help="write files only, do not start")
    sub.add_parser("uninstall", help="remove what 'install' created")
    args = parser.parse_args(argv)
    setup_logging()

    try:
        if args.command in ("toggle", "settings", "quit"):
            ipc.send(args.command)
            return 0
        if args.command == "install":
            from .install import install

            print("\n".join(install(enable=not args.no_enable)))
            return 0
        if args.command == "uninstall":
            from .install import uninstall

            print("\n".join(uninstall()))
            return 0
        lock = ipc.InstanceLock()
        if not lock.acquire():
            ipc.send("settings")  # already running: bring up its settings
            return 0
        try:
            from .legacy import migrate_dirs

            migrate_dirs()
            return Service().run()
        finally:
            lock.release()
    except AppError as exc:
        notify_outside(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
