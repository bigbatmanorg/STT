"""Small always-on-top status window while recording and transcribing.

Recording: red dot, "Recording", a level meter fed by the real microphone and a
timer. Transcribing: amber dot and an animated loader. In real-time modes the
window is taller and shows the newest words in two lines below that row; the
meter gives way to them once the first words arrive. The size is fixed per
window, so a change of mode reopens it (``reopen``). The window is hidden
before the paste (``Overlay.hide`` returns once the runtime has hidden it), so
keyboard focus is back in the window the text goes to.

Focus (measured on KDE Plasma 6 Wayland, see reports/PROGRESS.md): the window
takes keyboard focus while it is shown; hiding it returns focus to the previous
window within ~20 ms. As a native Wayland window it appeared only on its first
show, so the service runs its windows on XWayland (``ui_env``).
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from neutralino import ui

from .controller import LISTENING, STARTING

log = logging.getLogger("stt.overlay")

ROUTE = "/overlay"
TRANSCRIBING = "transcribing"
WIDTH, HEIGHT = 300, 56
LIVE_WIDTH, LIVE_HEIGHT = 440, 100  # real-time modes: the status row + two lines of text
LIVE_ROW = 44  # height of the status row in the live layout
LIVE_CHARS = 300  # the text shown is the tail of the transcript, at most this long
CLOSE_TIMEOUT = 5.0
BARS = 18
FPS = 15
BAR_MIN, BAR_MAX = 3, 26  # px
ATTACK, RELEASE = 0.7, 0.25  # smoothing toward louder / quieter levels

# phase -> label, dot colour, level meter shown, loader shown
VIEWS: dict[str, tuple[str, str, bool, bool]] = {
    STARTING: ("Starting…", "gray.5", True, False),
    LISTENING: ("Recording", "red.6", True, False),
    TRANSCRIBING: ("Transcribing", "yellow.6", False, True),
}


def ui_env(env: Mapping[str, str]) -> dict[str, str] | None:
    """Environment for the window runtimes: XWayland on a Wayland session when an
    X display exists; None (keep the environment) otherwise."""
    wayland = bool(env.get("WAYLAND_DISPLAY")) or env.get("XDG_SESSION_TYPE") == "wayland"
    if wayland and env.get("DISPLAY") and not env.get("GDK_BACKEND"):
        return {**env, "GDK_BACKEND": "x11"}
    return None


def overlay_supported(env: Mapping[str, str]) -> bool:
    """False on Wayland without XWayland: there the window appears only once."""
    backend = env.get("GDK_BACKEND", "").split(",")[0].strip()
    if backend:
        return backend == "x11"
    return not (env.get("WAYLAND_DISPLAY") or env.get("XDG_SESSION_TYPE") == "wayland")


def smooth(current: list[float], target: list[float]) -> list[float]:
    return [c + (t - c) * (ATTACK if t > c else RELEASE) for c, t in zip(current, target, strict=True)]


def bar_height(level: float) -> int:
    return round(BAR_MIN + (BAR_MAX - BAR_MIN) * min(1.0, max(0.0, level)))


def vh(px: float, height: int = HEIGHT) -> str:
    """A length designed in px for a ``height``-px window, as a share of the window height."""
    return f"{px * 100 / height:.2f}vh"


def tail(text: str, limit: int = LIVE_CHARS) -> str:
    """The end of the transcript, cut at a word boundary, with an ellipsis when cut."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    space = cut.find(" ")
    return "…" + (cut[space + 1 :] if 0 <= space < limit // 4 else cut)


def dot_style(color: str, height: int = HEIGHT) -> dict[str, Any]:
    side = vh(12, height)
    return {
        "width": side,
        "height": side,
        "borderRadius": "50%",
        "flex": "none",
        "background": f"var(--mantine-color-{color.replace('.', '-')})",
    }


def bar_style(height: int, window: int = HEIGHT) -> dict[str, Any]:
    return {
        "width": vh(4, window),
        "height": vh(height, window),
        "borderRadius": vh(2, window),
        "flex": "none",
        "background": "var(--mantine-color-red-5)",
    }


def display_scale(env: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> float:
    """Scale of the X display (Xft.dpi / 96), 1.0 when unknown.

    KDE with "apply scaling themselves" for XWayland sets Xft.dpi (144 at 150 %):
    WebKit then draws page content larger, but window sizes stay in X pixels.
    """
    exe = shutil.which("xrdb", path=env.get("PATH"))
    if not env.get("DISPLAY") or exe is None:
        return 1.0
    try:
        out = run(
            [exe, "-query"], env=dict(env), capture_output=True, text=True, timeout=2, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 1.0
    for line in out.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Xft.dpi":
            try:
                return min(4.0, max(1.0, float(value.strip()) / 96))
            except ValueError:
                return 1.0
    return 1.0


def format_elapsed(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


class Overlay:
    """Create with the application before ``start()``; ``open()`` after it."""

    def __init__(
        self,
        app: ui.Application,
        levels: Callable[[int], list[float]],
        clock: Callable[[], float] = time.monotonic,
    ):
        self.app = app
        self.levels = levels
        self.clock = clock
        self._window: Any = None  # SyncWindowApi once open
        self._handle: Any = None  # ui.Window, to close it
        self.text_scale = 1.0  # set by open(), used when the page is built
        self.scale = 1.0
        self.live = False  # layout with live text (real-time modes); set by open()
        self.height = HEIGHT  # design height of the open window's layout
        self._text = ""
        self.words: Any = None
        self._lock = threading.Lock()
        self._phase = ""  # "" = hidden
        self._since = 0.0
        self._shown_heights: list[int] = []
        self._shown_time = "0:00"
        self._smoothed = [0.0] * BARS
        self._wake = threading.Event()
        self._closing = False
        self._thread: threading.Thread | None = None
        self.dot: Any = None
        self.label: Any = None
        self.meter: Any = None
        self.bars: list[Any] = []
        self.loader: Any = None
        self.timer: Any = None
        app.page(ROUTE)(self.build_page)

    def build_page(self) -> None:
        # All sizes in vh (fractions of the window height), never px or rem: the
        # content then fills the window exactly whatever the display scaling.
        # Fixed to the window edges: the page container's own padding is in rem,
        # which grows with Xft.dpi, and pushed the content out of the window.
        h = self.height
        with ui.Box(
            bg="dark.7",
            c="gray.0",
            styles={
                "position": "fixed",
                "inset": "0",
                "height": "100vh",
                "width": "100vw",
                "padding": f"0 {vh(16, h)}",
                "boxSizing": "border-box",
                "display": "flex",
                "flexDirection": "column",
                "justifyContent": "center",
                "overflow": "hidden",
                # WebKit zooms text (only text) by the display scale: undo it here.
                "fontSize": vh(14 / self.text_scale, h),
                "lineHeight": 1,
            },
        ):
            with ui.Box(
                styles={
                    "display": "flex",
                    "alignItems": "center",
                    "gap": vh(10, h),
                    "flex": "none",
                    "height": vh(LIVE_ROW if self.live else HEIGHT, h),
                }
            ):
                self.dot = ui.Box(styles=dot_style("red.6", h))
                self.label = ui.Text(
                    "Recording",
                    fw=600,
                    styles={"fontSize": "inherit", "whiteSpace": "nowrap", "flex": "none"},
                )
                with ui.Box(
                    styles={
                        "flex": "1",
                        "minWidth": "0",  # the meter gives way, never the text
                        "overflow": "hidden",
                        "height": vh(BAR_MAX, h),
                        "display": "flex",
                        "alignItems": "center",
                        "gap": vh(2, h),
                    }
                ) as meter:
                    self.bars = [ui.Box(styles=bar_style(BAR_MIN, h)) for _ in range(BARS)]
                self.meter = meter
                self.loader = ui.Loader(type="dots", size="sm", color="yellow", visible=False)
                self.timer = ui.Text(
                    "0:00",
                    c="gray.4",
                    styles={
                        "fontSize": "inherit",
                        "fontVariantNumeric": "tabular-nums",
                        "marginLeft": "auto",
                        "flex": "none",
                    },
                )
            self.words = None
            if self.live:
                # Two lines, bottom-aligned: when the text is longer, its start is cut
                # off at the top and the newest words stay visible.
                with ui.Box(
                    styles={
                        "flex": "none",
                        "height": vh(2 * 19, h),
                        "marginBottom": vh(10, h),
                        "overflow": "hidden",
                        "display": "flex",
                        "flexDirection": "column",
                        "justifyContent": "flex-end",
                    }
                ):
                    self.words = ui.Text(
                        "Speak now…",
                        c="gray.5",
                        styles={"fontSize": "inherit", "lineHeight": vh(19, h), "overflowWrap": "anywhere"},
                    )
        self._shown_heights = [BAR_MIN] * BARS

    # ------------------------------------------------------------ lifecycle

    def open(self, scale: float = 1.0, live: bool = False) -> None:
        """Create the hidden window (``scale``: display scale, see ``display_scale``;
        ``live``: layout with live text); log and stay disabled when that fails."""
        with self._lock:
            self._open(scale, live)
        if self._window is not None and self._thread is None:
            self._thread = threading.Thread(target=self._animate, name="stt-overlay", daemon=True)
            self._thread.start()

    def reopen(self, live: bool) -> None:
        """Switch the layout (the window size is fixed, so this replaces the window).
        Call while it is hidden; does nothing when the layout is already right."""
        with self._lock:
            if live == self.live or self._phase:
                return
            handle, self._handle, self._window = self._handle, None, None
            if handle is not None:
                try:
                    handle.close().result(CLOSE_TIMEOUT)
                except Exception as exc:
                    log.warning("closing the status window failed: %s", exc)
            self._open(self.scale, live)
        if self._window is not None and self._thread is None:
            self._thread = threading.Thread(target=self._animate, name="stt-overlay", daemon=True)
            self._thread.start()

    def _open(self, scale: float, live: bool) -> None:
        base_w, base_h = (LIVE_WIDTH, LIVE_HEIGHT) if live else (WIDTH, HEIGHT)
        width, height = round(base_w * scale), round(base_h * scale)
        self.text_scale = self.scale = scale
        self.live, self.height = live, base_h
        self.label = self.words = None  # until the new page is built
        try:
            win = self.app.window(
                ROUTE,
                title="STT status",
                width=width,
                height=height,
                options={
                    "hidden": True,
                    "alwaysOnTop": True,
                    "borderless": True,
                    "skipTaskbar": True,
                    "center": True,
                    # Fixed size through min = max. "resizable": False made the runtime
                    # (6.11.0, X11) keep the window 232 px tall whatever the height.
                    "resizable": True,
                    "minWidth": width,
                    "minHeight": height,
                    "maxWidth": width,
                    "maxHeight": height,
                },
            )
            if win is None or win.native is None:
                raise RuntimeError("the window was not created")
            managed = self.app.native.windows.get(win.native.id)
            if managed is None:
                raise RuntimeError("the window closed while it was created")
            self._window, self._handle = managed.window, win
        except Exception as exc:
            log.warning("status window unavailable: %s", exc)

    def close(self) -> None:
        self._closing = True
        self._wake.set()

    # ------------------------------------------------------------ state

    def show(self, phase: str) -> None:
        with self._lock:
            if self._window is None or self.label is None or phase not in VIEWS:
                return
            if phase == self._phase:
                return
            first = not self._phase
            self._phase = phase
            label, color, meter, loader = VIEWS[phase]
            if first:
                self._text = ""
            with self.app.batch():
                self.dot.update(styles=dot_style(color, self.height))
                self.label.update(text=label)
                self.meter.update(visible=meter and not self._text)
                self.loader.update(visible=loader)
                if first:
                    self._since = self.clock()
                    self._smoothed = [0.0] * BARS
                    self.timer.update(text="0:00")
                    for bar in self.bars:
                        bar.update(styles=bar_style(BAR_MIN, self.height))
                    self._shown_heights, self._shown_time = [BAR_MIN] * BARS, "0:00"
                    if self.words is not None:
                        self.words.update(text="Speak now…", c="gray.5")
            if first:
                self._call(self._window.show)
        self._wake.set()

    def set_text(self, text: str) -> None:
        """Show the words of a real-time session (live layout, while shown)."""
        with self._lock:
            if self._window is None or self.words is None or not self._phase:
                return
            shown = tail(text)
            if not shown or shown == self._text:
                return
            first = not self._text
            self._text = shown
            try:
                with self.app.batch():
                    self.words.update(text=shown, c="gray.0")
                    if first:
                        self.meter.update(visible=False)  # the words replace the meter
            except Exception as exc:
                log.debug("status window update failed: %s", exc)

    def hide(self) -> None:
        """Hide and return once the runtime has done it."""
        with self._lock:
            if self._window is None or not self._phase:
                return
            self._phase = ""
            self._call(self._window.hide)

    def _call(self, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception as exc:
            log.warning("status window: %s", exc)

    def _animate(self) -> None:
        while not self._closing:
            with self._lock:
                phase = self._phase
            if phase not in (STARTING, LISTENING):
                self._wake.wait()
                self._wake.clear()
                continue
            self._tick()
            time.sleep(1 / FPS)

    def _tick(self) -> None:
        with self._lock:
            if self._phase not in (STARTING, LISTENING):
                return
            self._smoothed = smooth(self._smoothed, self.levels(BARS))
            heights = [bar_height(v) for v in self._smoothed]
            elapsed = format_elapsed(self.clock() - self._since)
            try:
                with self.app.batch():
                    for bar, old, new in zip(self.bars, self._shown_heights, heights, strict=True):
                        if old != new:
                            bar.update(styles=bar_style(new, self.height))
                    if self._shown_time != elapsed:
                        self.timer.update(text=elapsed)
            except Exception as exc:  # window gone during shutdown
                log.debug("status window update failed: %s", exc)
                return
            self._shown_heights, self._shown_time = heights, elapsed
