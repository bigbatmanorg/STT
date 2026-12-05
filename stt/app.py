"""STT service: tray icon, settings window and the command channel.

Run:     uv run stt                 start the service (or open Settings if it runs)
         uv run stt toggle          start / stop dictation (bind this to a shortcut)
         uv run stt install         start at sign-in (Linux: systemd unit; Windows: Run key)
Build:   neutralino build           portable directory (needs Python 3.11+)
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import shutil
import signal
import struct
import subprocess
import sys
import threading
import wave
import zlib
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from neutralino import NativeError, ui

from . import APP_ID, APP_NAME, VERSION, AppError, ipc
from .config import Config, ConfigStore, clean, validate
from .controller import DELIVERING, LISTENING, STARTING, Controller, State
from .engines import DownloadStatus, Engines, ModelDownload
from .models import ModelManager
from .overlay import TRANSCRIBING, Overlay, display_scale, overlay_supported, ui_env
from .recorder import Recorder
from .shortcut import GlobalShortcut, ShortcutStatus, WindowsShortcut

log = logging.getLogger("stt")

# The window starts hidden and closing it only hides it (exitProcessOnClose=False).
# Routes beyond "restricted": the tray, notifications and showing/hiding the window.
ROUTES = [
    *ui.profile_routes("restricted"),
    "os.setTray",
    "os.showNotification",
    "window.show",
    "window.hide",
    "window.focus",
]

ICON_COLORS = {
    "idle": (90, 140, 230),  # blue
    STARTING: (150, 150, 150),  # gray: microphone opening, do not speak yet
    LISTENING: (220, 40, 40),  # red: speak now
    "transcribing": (235, 170, 20),  # amber
}
TOGGLE_LABEL = {
    State.IDLE: "Start dictation",
    State.RECORDING: "Stop and transcribe",
    State.TRANSCRIBING: "Transcribing…",
}
SOURCE_CHOICES = [
    {"value": "remote", "label": "Remote server"},
    {"value": "local", "label": "Local model"},
]
PASTE_CHOICES = [
    {"value": "ctrl+v", "label": "Ctrl+V"},
    {"value": "ctrl+shift+v", "label": "Ctrl+Shift+V (terminals)"},
    {"value": "shift+insert", "label": "Shift+Insert"},
]


def circle_png(path: Path, rgb: tuple[int, int, int], size: int = 64) -> Path:
    """A filled circle with a light ring, 8-bit RGBA PNG, built with zlib."""
    rows = bytearray()
    c, r = (size - 1) / 2, size / 2 - 2
    for y in range(size):
        rows.append(0)
        for x in range(size):
            d = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
            if d <= r - 5:
                rows += bytes((*rgb, 255))
            elif d <= r:
                rows += bytes((245, 245, 245, 255))
            else:
                rows += bytes((0, 0, 0, 0))

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(rows)))
        + chunk(b"IEND", b"")
    )
    return path


def silence_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def mode_label(cfg: Config) -> str:
    """The recognition mode a saved config uses, e.g. "Local model · real-time"."""
    source = "Local model" if cfg.source == "local" else "Remote server"
    return f"{source} · real-time" if cfg.realtime else source


def models_dir(paths: ui.AppPaths) -> Path:
    """Linux: the data folder. Windows: %LOCALAPPDATA%\\<id>\\models, because the data
    folder is in the roaming profile, which must not carry a 1.4 GB model."""
    if sys.platform == "win32":
        return paths.cache_dir.parent / "models"
    return paths.data_dir / "models"


def toggle_command() -> str:
    from .install import launcher

    return " ".join([*launcher(), "toggle"])


class Service:
    def __init__(self) -> None:
        from .transcribe import transcribe

        self.paths = ui.AppPaths(APP_ID)
        self.store = ConfigStore(self.paths.config_dir / "config.json")
        self.models = ModelManager(models_dir(self.paths))
        self.models.cleanup()  # staging left by an interrupted install
        self.engines = Engines(self.models, remote=transcribe)
        self.model_status = ui.State(DownloadStatus("missing", 0.0, ""))
        self.download = ModelDownload(self.models, self.on_model_status)
        self.model_status.set(self.download.status())
        env = ui_env(os.environ)
        effective = env if env is not None else os.environ
        # On X (XWayland) window sizes are device pixels while pages follow Xft.dpi.
        self.scale = display_scale(effective) if overlay_supported(effective) else 1.0
        self._stop_requested = False
        width, height = round(560 * self.scale), round(640 * self.scale)
        self.app = ui.Application(
            title=APP_NAME,
            app_id=APP_ID,
            width=width,
            height=height,
            profile="custom",
            native_allow_list=ROUTES,
            # On X11 a window created hidden opened at 200x200 (runtime 6.11.0): the
            # minimum size is the only size hint it keeps.
            window_options={
                "hidden": True,
                "exitProcessOnClose": False,
                "minWidth": width,
                "minHeight": height,
            },
            env=env,
        )
        self.recorder = Recorder()
        self.overlay: Overlay | None = None
        if overlay_supported(effective):
            self.overlay = Overlay(self.app, self.recorder.levels)
        else:
            log.warning("status window disabled: on Wayland it needs XWayland (DISPLAY is not set)")
        self.icons: dict[str, str] = {}  # app-path-relative, filled after start
        self.icon = "idle"
        self._desktop: Any = None
        self._desktop_lock = threading.Lock()
        self._tray_lock = threading.Lock()
        self.status = ui.State(self.readiness())
        self.shortcut_text = ui.State("Connecting to the desktop…")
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
        self.app.page("/")(self.build_page)

    def stage_tray_icons(self) -> None:
        """The runtime reads the tray icon relative to its app directory (its private
        temp root), so the icons must be written there."""
        root = getattr(self.app.native.async_app.process, "root", None)
        if root is None:
            raise AppError("The window runtime is not running; cannot create the tray icon.")
        folder = Path(root) / "icons"
        folder.mkdir(mode=0o700, exist_ok=True)
        for key, rgb in ICON_COLORS.items():
            circle_png(folder / f"tray-{key}.png", rgb)
            self.icons[key] = f"/icons/tray-{key}.png"

    def on_shortcut(self) -> None:
        threading.Thread(target=self.controller.toggle, name="stt-toggle", daemon=True).start()

    def on_shortcut_status(self, status: ShortcutStatus) -> None:
        log.info("shortcut: available=%s trigger=%r %s", status.available, status.trigger, status.message)
        if not status.available:
            self.shortcut_text.set(f"Global shortcut unavailable: {status.message}")
        elif status.trigger:
            self.shortcut_text.set(f"Shortcut: {status.trigger}")
        else:
            self.shortcut_text.set(f"Shortcut: {status.message or 'not set up yet'}")

    # ---------------------------------------------------------------- desktop

    def desktop(self) -> Any:
        from .desktop import create

        with self._desktop_lock:
            if self._desktop is None:
                self._desktop = create(self.paths.config_dir / "remote-desktop.token")
            return self._desktop

    def notify(self, message: str) -> None:
        log.info("notify: %s", message)
        try:
            self.app.native.os.show_notification(APP_NAME, message, "INFO")
        except (NativeError, RuntimeError) as exc:
            log.warning("notification failed: %s", exc)

    def on_state(self, state: State, message: str) -> None:
        if state is State.RECORDING:
            self.icon = LISTENING if message == LISTENING else STARTING
            text = (
                "Recording… press the shortcut again to stop"
                if message == LISTENING
                else "Opening the microphone…"
            )
        elif state is State.TRANSCRIBING:
            self.icon = "transcribing"
            text = "Pasting…" if message == DELIVERING else "Transcribing…"
        else:
            self.icon, text = "idle", message or self.readiness()
        if self.overlay is not None:
            if state is State.RECORDING:
                self.overlay.show(self.icon)
            elif state is State.TRANSCRIBING and message != DELIVERING:
                self.overlay.show(TRANSCRIBING)
            else:
                self.overlay.hide()  # before the paste: focus goes back to the target window
                if state is State.IDLE:
                    self.match_overlay()  # the mode may have changed during the dictation
        self.status.set(text)
        self.update_tray()

    def on_live_text(self, text: str) -> None:
        if self.overlay is not None:
            self.overlay.set_text(text)

    def match_overlay(self) -> None:
        """Real-time modes use the taller status window; switch it in the background."""
        if self.overlay is not None and self.overlay.live != self.store.get().realtime:
            overlay = self.overlay
            threading.Thread(
                target=lambda: overlay.reopen(self.store.get().realtime),
                name="stt-overlay-reopen",
                daemon=True,
            ).start()

    def readiness(self) -> str:
        cfg = self.store.get()
        if validate(cfg):
            return "Not set up: fill in the settings"
        if cfg.source == "local" and not self.models.installed():
            return "Not set up: download the local model"
        return "Ready"

    def on_model_status(self, status: DownloadStatus) -> None:
        self.model_status.set(status)
        if status.state in ("installed", "missing"):  # finished or removed
            if status.state == "installed":
                self.engines.prepare(self.store.get())
            if getattr(self, "controller", None) is not None and self.controller.state is State.IDLE:
                self.status.set(self.readiness())

    def settings_changed(self, cfg: Config) -> None:
        self.engines.prepare(cfg)
        if self.controller.state is State.IDLE:
            self.on_state(State.IDLE, "")

    def update_tray(self) -> None:
        state = self.controller.state
        items = [
            {"id": "status", "text": self.status.value[:80], "isDisabled": True},
            {"text": "-"},
            {"id": "toggle", "text": TOGGLE_LABEL[state], "isDisabled": state is State.TRANSCRIBING},
            {"id": "settings", "text": "Settings…"},
            {"text": "-"},
            {"id": "quit", "text": f"Quit {APP_NAME}"},
        ]
        with self._tray_lock:
            try:
                self.app.native.os.set_tray(icon=self.icons[self.icon], menu_items=items)
            except (NativeError, RuntimeError) as exc:
                log.warning("tray update failed: %s", exc)

    def show_settings(self) -> None:
        self.app.native.window.show()
        self.app.native.window.focus()

    def hide_settings(self) -> None:
        self.app.native.window.hide()

    # ---------------------------------------------------------------- page

    def build_page(self) -> None:
        cfg = self.store.get()
        with ui.Stack(gap="xs", p="md"):
            with ui.Group(justify="space-between"):
                ui.Title(f"{APP_NAME} settings", order=4)
                in_use = ui.Badge(f"In use: {mode_label(cfg)}", variant="light", size="lg")
                self.status.bind(
                    in_use, "color", lambda s: "yellow" if s.startswith("Not set up") else "green"
                )
            status = ui.Text("", size="sm")
            self.status.bind(status, "text", lambda s: f"Status: {s}")
            ui.Text(
                f"Closing this window keeps {APP_NAME} running in the tray; quit from the tray menu.",
                size="xs",
                dimmed=True,
            )
            if self.store.warning:
                ui.Alert(title="Settings file", text=self.store.warning, color="yellow")
            with ui.Tabs(value="recognition", keep_mounted=True):
                with ui.TabsList():
                    ui.TabsTab(value="recognition", label="Recognition")
                    ui.TabsTab(value="shortcut", label="Shortcut")
                with ui.TabsPanel(value="recognition", styles={"paddingTop": 8}):
                    self.build_recognition(cfg, in_use)
                with ui.TabsPanel(value="shortcut", styles={"paddingTop": 8}):
                    self.build_shortcut()

    def build_recognition(self, cfg: Config, in_use: Any) -> None:
        def read(values: dict[str, Any]) -> Config:
            # Hidden fields (server settings while "Local model" is chosen) are not
            # submitted: keep their saved values.
            saved = self.store.get()
            text = {
                k: str(values[k] or "") if k in values else getattr(saved, k)
                for k in ("base_url", "api_key", "model", "language", "paste_keys", "source")
            }
            return clean(Config(**text, realtime=bool(values.get("realtime")), hotkey=saved.hotkey))

        def save(ev: ui.SubmitEvent) -> None:
            new = read(ev.values)
            errors = validate(new)
            if errors:
                form.set_errors(errors)
                result.update(text="Not saved: fix the marked fields.")
                return
            try:
                self.store.set(new)
            except OSError as exc:
                result.update(text=f"Not saved: cannot write {self.store.path}: {exc.strerror}")
                return
            result.update(text=f"Saved to {self.store.path}")
            in_use.update(text=f"In use: {mode_label(new)}")
            unsaved.update(visible=False)
            self.settings_changed(new)

        def test() -> None:
            new = read(form.values())
            errors = validate(new)
            if errors:
                form.set_errors(errors)
                result.update(text="Fix the marked fields first.")
                return
            form.clear_errors()
            test_button.update(loading=True)
            where = "the local model" if new.source == "local" else "the server"
            result.update(text=f"Sending one second of silence to {where}…")
            try:
                result.update(text=self.engines.test(new, silence_wav()))
            except AppError as exc:
                result.update(text=f"Test failed: {exc}")
            finally:
                test_button.update(loading=False)

        def changed(values: Mapping[str, Any]) -> bool:
            saved = self.store.get()
            return values.get("source") != saved.source or bool(values.get("realtime")) != saved.realtime

        with ui.Form(on_submit=save) as form:
            with ui.Stack(gap="xs"):
                ui.SegmentedControl(name="source", data=SOURCE_CHOICES, value=cfg.source, full_width=True)
                ui.Checkbox(
                    name="realtime",
                    label="Real-time: recognize while you speak and show the words",
                    checked=cfg.realtime,
                    size="sm",
                )
                unsaved = ui.Alert(
                    text="Not in use yet: press Save to switch.", color="yellow", styles={"padding": 6}
                )
                form.show_when(unsaved, changed)
                with ui.Paper(with_border=True, p="sm", radius="md") as remote:
                    with ui.Stack(gap="xs"):
                        ui.TextInput(
                            name="base_url",
                            label="API base URL",
                            value=cfg.base_url,
                            placeholder="https://api.openai.com/v1",
                            description="OpenAI-compatible; /audio/transcriptions or /realtime is added",
                            size="xs",
                        )
                        with ui.Group(gap="sm", grow=True):
                            ui.PasswordInput(
                                name="api_key",
                                label="API key (empty if none)",
                                value=cfg.api_key,
                                size="xs",
                            )
                            ui.TextInput(
                                name="model",
                                label="Model (real-time model if checked)",
                                value=cfg.model,
                                size="xs",
                            )
                with ui.Paper(with_border=True, p="sm", radius="md") as local:
                    with ui.Stack(gap="xs"):
                        self.build_model_panel()
                form.show_when(remote, lambda values: values.get("source") != "local")
                form.show_when(local, lambda values: values.get("source") == "local")
                with ui.Group(gap="sm", grow=True):
                    ui.TextInput(
                        name="language",
                        label="Language (en, cs; empty = detect)",
                        value=cfg.language,
                        placeholder="en",
                        size="xs",
                    )
                    ui.Select(
                        name="paste_keys",
                        label="Paste with",
                        data=PASTE_CHOICES,
                        value=cfg.paste_keys,
                        allow_deselect=False,
                        size="xs",
                    )
                with ui.Group(gap="sm"):
                    ui.Button("Save", type="submit", size="sm")
                    test_button = ui.Button("Test", variant="light", size="sm", on_click=test)
        result = ui.Text("", size="sm")

    def build_shortcut(self) -> None:
        with ui.Stack(gap="sm"):
            shortcut_line = ui.Text("", fw=600)
            self.shortcut_text.bind(shortcut_line, "text")
            if sys.platform == "win32":
                hint = (
                    "Press the shortcut once to record, again to transcribe and paste. STT "
                    "registers it itself while it runs. Type your own keys below, e.g. "
                    "ctrl+shift+space, alt+q or f9 (modifiers: ctrl, alt, shift, win). Keys "
                    "Windows or another program already uses (e.g. win+h) are taken over "
                    "while STT runs and work as before after it quits."
                )
            else:
                hint = (
                    "Press the shortcut once to record, again to transcribe and paste. "
                    "“Set up shortcut” asks the desktop to register it; choose or confirm the "
                    "key in the desktop's dialog (suggested: Ctrl+Alt+D)."
                )
            ui.Text(hint, size="sm")

            def setup_shortcut() -> None:
                if self.shortcut is None:
                    shortcut_result.update(text="Global shortcuts are not supported on this system yet.")
                    return
                setup_button.update(loading=True)
                shortcut_result.update(text="Waiting for the desktop's shortcut dialog…")
                try:
                    trigger = self.shortcut.bind()
                    shortcut_result.update(
                        text=f"Shortcut set: {trigger}" if trigger else "Bound, but no key was assigned."
                    )
                except AppError as exc:
                    shortcut_result.update(text=str(exc))
                finally:
                    setup_button.update(loading=False)

            if isinstance(self.shortcut, WindowsShortcut):
                self.build_hotkey_form()
            with ui.Group(gap="sm"):
                setup_button = ui.Button(
                    "Register again" if sys.platform == "win32" else "Set up shortcut",
                    variant="light",
                    size="sm",
                    on_click=setup_shortcut,
                )
            shortcut_result = ui.Text("", size="sm")
            ui.Text(
                "To use another key, bind a shortcut to this command instead:"
                if sys.platform == "win32"
                else "Without the desktop's shortcut service, bind a shortcut to this command instead:",
                size="sm",
                dimmed=True,
            )
            ui.Code(toggle_command(), block=True)
            ui.Text(f"Version {VERSION}. Settings file: {self.store.path}", size="xs", dimmed=True)

    def build_hotkey_form(self) -> None:
        """Windows: choose the keys; saved only when Windows accepted them."""
        shortcut = self.shortcut
        assert isinstance(shortcut, WindowsShortcut)

        def save(ev: ui.SubmitEvent) -> None:
            text = str(ev.values.get("hotkey") or "")
            new = clean(replace(self.store.get(), hotkey=text))
            error = validate(new).get("hotkey")
            if error:
                form.set_errors({"hotkey": error})
                return
            form.clear_errors()
            try:
                label = shortcut.change(new.hotkey)
            except AppError as exc:
                form.set_errors({"hotkey": str(exc)})
                return
            try:
                self.store.set(new)
            except OSError as exc:
                hotkey_result.update(text=f"{label} works now, but was not saved: {exc.strerror}")
                return
            hotkey_result.update(text=f"Saved: {label}")

        with ui.Form(on_submit=save) as form:
            with ui.Group(gap="sm", align="flex-end"):
                ui.TextInput(
                    name="hotkey",
                    label="Shortcut keys",
                    value=self.store.get().hotkey,
                    placeholder="ctrl+alt+d",
                    size="xs",
                )
                ui.Button("Save shortcut", type="submit", size="xs")
        hotkey_result = ui.Text("", size="sm")

    def build_model_panel(self) -> None:
        """State of the local model with Download / Cancel / Remove (inside the form)."""
        m = self.models.manifest
        ui.Text(
            f"{m.data.get('display_name', m.model_id)} · licence {m.data.get('license', '')}",
            size="sm",
            fw=600,
        )
        message = ui.Text("", size="sm")
        self.model_status.bind(message, "text", lambda s: s.message)
        bar = ui.Progress(value=0)
        self.model_status.bind(bar, "value", lambda s: s.percent)
        self.model_status.bind(bar, "visible", lambda s: s.state in ("downloading", "partial", "failed"))
        with ui.Group(gap="sm"):
            get = ui.Button("Download model", variant="light", on_click=self.download.start)
            self.model_status.bind(get, "visible", lambda s: s.state in ("missing", "partial", "failed"))
            self.model_status.bind(
                get,
                "label",
                lambda s: "Resume download" if s.state in ("partial", "failed") else "Download model",
            )
            stop = ui.Button("Cancel", variant="subtle", on_click=self.download.cancel)
            self.model_status.bind(stop, "visible", lambda s: s.state == "downloading")

            def remove() -> None:
                try:
                    self.download.remove()
                    self.engines.local.unload()
                except AppError as exc:
                    self.model_status.set(DownloadStatus("failed", 0.0, str(exc)))

            drop = ui.Button("Remove model", variant="subtle", color="red", on_click=remove)
            self.model_status.bind(drop, "visible", lambda s: s.state in ("installed", "partial", "failed"))
        ui.Text(f"Stored in {self.models.root}", size="xs", dimmed=True)

    # ---------------------------------------------------------------- run

    def handle(self, command: str) -> str:
        if command == "toggle":
            self.controller.toggle()
            return self.controller.state.value
        if command == "settings":
            self.show_settings()
            return "ok"
        if command == "quit":
            self.stop()
            return "ok"
        return "pong"

    def on_tray(self, event: Any) -> None:
        item = event.data.get("id") if isinstance(event.data, dict) else None
        if item == "toggle":
            self.controller.toggle()
        elif item == "settings":
            self.show_settings()
        elif item == "quit":
            self.stop()

    def run(self) -> int:
        server = ipc.CommandServer(self.handle)
        self.app.start()
        try:
            self.app.native.events.on("trayMenuItemClicked", self.on_tray)
            self.app.native.events.on("windowClose", lambda event: self.hide_settings())
            # os.setTray crashes GTK if the window was never shown (runtime 6.11.0,
            # Linux): show it, create the tray, then hide it unless setup is needed.
            self.stage_tray_icons()
            self.app.native.window.show()
            self.update_tray()
            if self.readiness() == "Ready":
                self.hide_settings()
            server.start()
            if self.shortcut is not None:
                self.shortcut.start()
            if self.overlay is not None:
                self.overlay.open(scale=self.scale, live=self.store.get().realtime)
            self.engines.prepare(self.store.get())
            signal.signal(signal.SIGTERM, lambda *_: self.stop())
            code = self.app.run()
        finally:
            server.close()
            if self.overlay is not None:
                self.overlay.close()
            if self.shortcut is not None:
                self.shortcut.close()
            self.controller.shutdown()
            self.download.cancel()
            self.download.wait(10)  # the .part file stays complete up to its last write
            if self._desktop is not None:
                self._desktop.close()
        return exit_status(code, self._stop_requested)

    def stop(self) -> None:
        """Quit (tray, ``stt quit``, SIGTERM): a clean exit, so systemd does not restart it."""
        self._stop_requested = True
        self.app.request_stop()


def exit_status(code: int | None, stop_requested: bool) -> int:
    """The runtime reports 143 when the SDK stops it with SIGTERM; a stop we asked
    for is a success. Any other end keeps the runtime's code (systemd restarts it)."""
    return 0 if stop_requested else int(code or 0)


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

    folder = ui.AppPaths(APP_ID).location("log")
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
            from .install import ensure_runtime, install

            print(ensure_runtime())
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
            from .install import ensure_runtime
            from .legacy import migrate_dirs

            migrate_dirs()
            log.info(ensure_runtime())
            return Service().run()
        finally:
            lock.release()
    except AppError as exc:
        notify_outside(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
