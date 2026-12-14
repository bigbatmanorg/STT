"""Status window: helpers, and the real Tk window kept unmapped (never on the desktop)."""

import pytest

from stt.controller import LISTENING, STARTING
from stt.overlay import (
    BAR_MAX,
    BAR_MIN,
    BARS,
    TRANSCRIBING,
    Overlay,
    bar_height,
    display_scale,
    format_elapsed,
    parse_monitors,
    smooth,
    tail,
)


def test_meter_helpers():
    assert smooth([0.0, 1.0], [1.0, 0.0]) == [pytest.approx(0.7), pytest.approx(0.75)]
    assert bar_height(0.0) == BAR_MIN and bar_height(1.0) == BAR_MAX
    assert bar_height(-1) == BAR_MIN and bar_height(7) == BAR_MAX
    assert format_elapsed(0) == "0:00" and format_elapsed(65.9) == "1:05" and format_elapsed(-3) == "0:00"


def test_tail_keeps_the_newest_words():
    assert tail("  hello   world ") == "hello world"
    long = " ".join(f"word{i}" for i in range(200))
    shown = tail(long, 50)
    assert shown.startswith("…word") and shown.endswith("word199") and len(shown) <= 51
    assert tail("x" * 80, 50) == "…" + "x" * 50  # no space to cut at: cut anywhere


class Ran:
    def __init__(self, stdout="", error=None):
        self.stdout, self.error = stdout, error

    def __call__(self, *args, **kwargs):
        if self.error:
            raise self.error
        return self


X = {"DISPLAY": ":0", "PATH": "/usr/bin:/bin"}


def test_display_scale_from_xft_dpi():
    pytest.importorskip("shutil").which("xrdb") or pytest.skip("xrdb is not installed")
    assert display_scale(X, run=Ran("Xft.antialias:\t1\nXft.dpi:\t144\n")) == 1.5
    assert display_scale(X, run=Ran("Xft.dpi:\t96\n")) == 1.0
    assert display_scale(X, run=Ran("Xft.dpi:\t48\n")) == 1.0  # never shrink
    assert display_scale(X, run=Ran("Xft.dpi:\t9999\n")) == 4.0
    assert display_scale(X, run=Ran("")) == 1.0
    assert display_scale(X, run=Ran("Xft.dpi:\tlots\n")) == 1.0
    assert display_scale(X, run=Ran(error=OSError("gone"))) == 1.0
    assert display_scale({"PATH": "/usr/bin:/bin"}, run=Ran("Xft.dpi: 144")) == 1.0  # no X display


def test_primary_monitor_is_found_in_xrandr_output():
    two = "Monitors: 2\n 0: +eDP-1 1920/344x1080/194+0+0  eDP-1\n 1: +*DP-2 3840/941x2160/529+1920+0  DP-2\n"
    assert parse_monitors(two) == (1920, 0, 3840, 2160)
    assert parse_monitors(" 0: +Virtual-0 1536/-1x1152/-1+0+0  Virtual-0\n") is None  # sizes unknown
    assert parse_monitors(" 0: +HDMI-1 1280/300x720/200+0+0  HDMI-1\n") == (0, 0, 1280, 720)
    assert parse_monitors("Monitors: 0\n") is None


@pytest.fixture
def overlay(tk_root):
    now, level = [100.0], [1.0]
    made = Overlay(
        tk_root,
        levels=lambda n: level * n,
        scale=1.5,
        clock=lambda: now[0],
        monitor=lambda: (1920, 0, 3840, 2160),
    )
    made.level = level
    shown = []
    made.win.deiconify = lambda: shown.append("show")  # keep it off the desktop
    made.win.lift = lambda: None
    made.win.withdraw = lambda: shown.append("hide")
    made.shown, made.now = shown, now
    yield made
    made.hide()


def text_of(overlay, tag):
    return overlay.canvas.itemcget(tag, "text")


def test_shows_once_at_the_bottom_centre_of_the_primary_monitor(overlay):
    overlay.show(STARTING)
    overlay.show(LISTENING)
    overlay.show(LISTENING)
    assert overlay.shown == ["show"] and text_of(overlay, "label") == "Recording"
    width, height, x, y = overlay.place
    assert (width, height) == (450, 84)  # 300x56 at 150 %
    assert x == 1920 + (3840 - 450) // 2 and 2160 * 0.8 < y < 2160 - 84
    overlay.show(TRANSCRIBING)
    assert text_of(overlay, "label") == "Transcribing"
    assert overlay.canvas.itemcget("meter", "state") == "hidden"
    overlay.hide()
    overlay.hide()
    assert overlay.shown == ["show", "hide"]


def test_tick_draws_levels_and_time_and_a_new_dictation_resets_them(overlay):
    overlay.show(LISTENING)
    overlay.now[0] += 65
    for _ in range(30):
        overlay._tick()
    assert text_of(overlay, "timer") == "1:05"
    x0, y0, x1, y1 = overlay.canvas.coords(f"bar{BARS - 1}")
    assert y1 - y0 == pytest.approx(BAR_MAX * 1.5, abs=1)
    overlay.hide()
    overlay.level[0] = 0.0
    overlay.show(STARTING)
    assert text_of(overlay, "timer") == "0:00"
    x0, y0, x1, y1 = overlay.canvas.coords("bar0")
    assert y1 - y0 == pytest.approx(BAR_MIN * 1.5, abs=1)


def test_live_layout_shows_words_instead_of_the_meter(overlay):
    overlay.show(LISTENING, live=True)
    assert overlay.place[:2] == (660, 150)
    assert text_of(overlay, "words") == "Speak now…"
    overlay.set_text("")
    overlay.set_text("hello world")
    assert text_of(overlay, "words") == "hello world"
    assert overlay.canvas.itemcget("meter", "state") == "hidden"
    overlay.show(TRANSCRIBING, live=True)
    assert text_of(overlay, "words") == "hello world"  # stays while the rest is recognized
    overlay.hide()
    overlay.show(LISTENING, live=True)
    assert text_of(overlay, "words") == "Speak now…"


def test_compact_layout_ignores_text(overlay):
    overlay.show(LISTENING)
    overlay.set_text("hello")
    assert overlay.text == "" and overlay.canvas.itemcget("meter", "state") == "normal"
    overlay.hide()
    overlay.set_text("late words")  # hidden: ignored
    assert overlay.text == ""
