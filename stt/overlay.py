"""Status window while dictating: recording (level meter, time) and transcribing.

A small borderless Tk window drawn on one canvas, always on top, at the bottom centre
of the primary monitor. It is an override-redirect X window: the window manager never
gives it keyboard focus, so the text is pasted into the window the user works in.
In the real-time modes it is taller and shows the recognized words.

All methods must be called on the Tk thread.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import time
import tkinter as tk
from collections.abc import Callable, Mapping
from tkinter import font as tkfont
from typing import Any

from .controller import LISTENING, STARTING

log = logging.getLogger("stt.overlay")

TRANSCRIBING = "transcribing"
WIDTH, HEIGHT = 300, 56
LIVE_WIDTH, LIVE_HEIGHT = 440, 100  # real-time modes: the status row + two lines of text
LIVE_ROW = 44  # height of the status row in the live layout
LIVE_CHARS = 300  # the text shown is the tail of the transcript, at most this long
BARS = 18
FPS = 20
BAR_MIN, BAR_MAX = 3, 26  # px
ATTACK, RELEASE = 0.7, 0.25  # smoothing toward louder / quieter levels
BOTTOM_GAP = 0.12  # distance from the monitor's bottom edge, as a part of its height

BG, FG, DIM, BORDER, BAR = "#1f2126", "#f1f3f5", "#9aa3af", "#3b4049", "#e9ecef"
# phase -> label, dot colour, level meter shown
VIEWS: dict[str, tuple[str, str, bool]] = {
    STARTING: ("Starting…", "#868e96", True),
    LISTENING: ("Recording", "#fa5252", True),
    TRANSCRIBING: ("Transcribing", "#fab005", False),
}


def smooth(current: list[float], target: list[float]) -> list[float]:
    return [c + (t - c) * (ATTACK if t > c else RELEASE) for c, t in zip(current, target, strict=True)]


def bar_height(level: float) -> int:
    return round(BAR_MIN + (BAR_MAX - BAR_MIN) * min(1.0, max(0.0, level)))


def tail(text: str, limit: int = LIVE_CHARS) -> str:
    """The end of the transcript, cut at a word boundary, with '…' when shortened."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    space = cut.find(" ")
    return "…" + (cut[space + 1 :] if 0 <= space < limit // 2 else cut)


def format_elapsed(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole // 60}:{whole % 60:02d}"


def display_scale(env: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> float:
    """Scale of the display (X: Xft.dpi / 96), 1.0 when unknown.

    KDE with "apply scaling themselves" for XWayland sets Xft.dpi (144 at 150 %) and
    leaves window sizes in device pixels: sizes and fonts are multiplied by this.
    Windows: the scale of the primary display.
    """
    if sys.platform == "win32":
        from .win32 import system_scale

        return system_scale()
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


def parse_monitors(text: str) -> tuple[int, int, int, int] | None:
    """``xrandr --listactivemonitors`` -> (x, y, width, height) of the primary monitor
    (the first one when none is marked), None when there is no monitor line."""
    found = None
    for line in text.splitlines():
        m = re.search(r"\s\+(\*?)\S*\s+(\d+)/\d+x(\d+)/\d+\+(\d+)\+(\d+)", line)
        if m is None:
            continue
        area = (int(m[4]), int(m[5]), int(m[2]), int(m[3]))
        if m[1]:
            return area
        found = found or area
    return found


def primary_monitor() -> tuple[int, int, int, int] | None:
    exe = shutil.which("xrandr")
    if exe is None:
        return None
    try:
        out = subprocess.run(
            [exe, "--listactivemonitors"], capture_output=True, text=True, timeout=2, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_monitors(out)


class Overlay:
    def __init__(
        self,
        root: tk.Misc,
        levels: Callable[[int], list[float]],
        scale: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        monitor: Callable[[], tuple[int, int, int, int] | None] = primary_monitor,
    ):
        self.levels = levels
        self.scale = scale
        self.clock = clock
        self.monitor = monitor
        self.phase = ""  # "" = hidden
        self.live = False
        self.text = ""
        self._since = 0.0
        self._smoothed = [0.0] * BARS
        self._frame = 0
        self._job: str | None = None
        self.place = (0, 0, 0, 0)  # width, height, x, y of the last layout
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        self._bold = tkfont.Font(root=root, family=family, size=-self._px(14), weight="bold")
        self._font = tkfont.Font(root=root, family=family, size=-self._px(14))
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        try:
            self.win.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(self.win, bg=BG, highlightthickness=1, highlightbackground=BORDER)
        self.canvas.pack(fill="both", expand=True)

    def _px(self, n: float) -> int:
        return round(n * self.scale)

    # ------------------------------------------------------------ drawing

    def _layout(self, live: bool) -> None:
        """Size, place and draw the window for a new dictation."""
        self.live = live
        w, h = (LIVE_WIDTH, LIVE_HEIGHT) if live else (WIDTH, HEIGHT)
        width, height = self._px(w), self._px(h)
        area = self.monitor() or (0, 0, self.win.winfo_screenwidth(), self.win.winfo_screenheight())
        x = area[0] + (area[2] - width) // 2
        y = area[1] + area[3] - height - round(area[3] * BOTTOM_GAP)
        self.place = (width, height, x, y)
        self.win.geometry(f"{width}x{height}+{x}+{y}")
        c, px = self.canvas, self._px
        c.delete("all")
        row = px(LIVE_ROW if live else HEIGHT)
        mid = row // 2
        if live:
            # Bottom-aligned: longer text grows upward, under the status row's background.
            c.create_text(
                px(16),
                height - px(10),
                anchor="sw",
                width=width - px(32),
                font=self._font,
                fill=DIM,
                text="Speak now…",
                tags="words",
            )
            c.create_rectangle(0, 0, width, row, fill=BG, outline="")
        c.create_oval(px(16), mid - px(5), px(26), mid + px(5), outline="", tags="dot")
        c.create_text(px(36), mid, anchor="w", font=self._bold, fill=FG, tags="label")
        c.create_text(width - px(16), mid, anchor="e", font=self._font, fill=DIM, text="0:00", tags="timer")
        self._bar_x = px(36) + self._bold.measure("Transcribing") + px(12)
        self._mid = mid
        for i in range(BARS):
            c.create_rectangle(0, 0, 0, 0, fill=BAR, outline="", tags=("meter", f"bar{i}"))
        for i in range(3):
            c.create_oval(0, 0, 0, 0, outline="", tags=("dots", f"dot{i}"))
        self._draw_bars([BAR_MIN] * BARS)

    def _draw_bars(self, heights: list[int]) -> None:
        px, step, width = self._px, self._px(6), self._px(4)
        for i, h in enumerate(heights):
            x = self._bar_x + i * step
            half = px(h) / 2
            self.canvas.coords(f"bar{i}", x, self._mid - half, x + width, self._mid + half)

    def _draw_dots(self) -> None:
        px = self._px
        for i in range(3):
            lit = (self._frame // 5) % 3 == i
            x, r = self._bar_x + i * px(12), px(4 if lit else 3)
            self.canvas.coords(f"dot{i}", x - r, self._mid - r, x + r, self._mid + r)
            self.canvas.itemconfigure(f"dot{i}", fill="#fab005" if lit else "#7a5d00")

    # ------------------------------------------------------------ state

    def show(self, phase: str, live: bool = False) -> None:
        """Show a phase; ``live`` (layout with words) is read when the window appears."""
        if phase not in VIEWS or phase == self.phase:
            return
        first = not self.phase
        self.phase = phase
        if first:
            self.text = ""
            self._since = self.clock()
            self._smoothed = [0.0] * BARS
            self._layout(live)
        label, color, meter = VIEWS[phase]
        c = self.canvas
        c.itemconfigure("dot", fill=color)
        c.itemconfigure("label", text=label)
        c.itemconfigure("meter", state="normal" if meter and not self.text else "hidden")
        c.itemconfigure("dots", state="hidden" if meter else "normal")
        if first:
            self.win.deiconify()
            self.win.lift()
        if self._job is None:
            self._tick()

    def set_text(self, text: str) -> None:
        """Show the words of a real-time session (live layout, while shown)."""
        if not self.phase or not self.live:
            return
        shown = tail(text)
        if not shown or shown == self.text:
            return
        self.text = shown
        self.canvas.itemconfigure("words", text=shown, fill=FG)
        self.canvas.itemconfigure("meter", state="hidden")  # the words replace the meter

    def hide(self) -> None:
        if not self.phase:
            return
        self.phase = ""
        if self._job is not None:
            self.win.after_cancel(self._job)
            self._job = None
        self.win.withdraw()

    def _tick(self) -> None:
        self._job = None
        if not self.phase:
            return
        self._frame += 1
        if self.phase == TRANSCRIBING:
            self._draw_dots()
        else:
            self._smoothed = smooth(self._smoothed, self.levels(BARS))
            self._draw_bars([bar_height(v) for v in self._smoothed])
            self.canvas.itemconfigure("timer", text=format_elapsed(self.clock() - self._since))
        self._job = self.win.after(1000 // FPS, self._tick)
