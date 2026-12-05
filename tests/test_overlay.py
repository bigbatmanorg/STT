"""Status window logic with fake window and components (the real window: GUI check)."""

import contextlib
import sys

import pytest

from stt.controller import LISTENING, STARTING
from stt.overlay import (
    BAR_MAX,
    BAR_MIN,
    BARS,
    TRANSCRIBING,
    Overlay,
    bar_height,
    bar_style,
    display_scale,
    dot_style,
    format_elapsed,
    overlay_supported,
    smooth,
    ui_env,
    vh,
)


def test_ui_env_uses_xwayland_only_on_wayland_with_a_display():
    wl = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":1"}
    assert ui_env(wl) == {**wl, "GDK_BACKEND": "x11"}
    assert ui_env({"WAYLAND_DISPLAY": "wayland-0"}) is None  # no XWayland
    assert ui_env({"DISPLAY": ":0"}) is None  # X11 session already
    assert ui_env({**wl, "GDK_BACKEND": "wayland"}) is None  # the user's choice wins
    assert ui_env({"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":1"})["GDK_BACKEND"] == "x11"


def test_overlay_supported():
    assert overlay_supported({"DISPLAY": ":0"})
    assert overlay_supported({"WAYLAND_DISPLAY": "w", "DISPLAY": ":1", "GDK_BACKEND": "x11"})
    assert not overlay_supported({"WAYLAND_DISPLAY": "w"})
    assert not overlay_supported({"DISPLAY": ":1", "GDK_BACKEND": "wayland"})


def test_meter_helpers():
    assert smooth([0.0, 1.0], [1.0, 0.0]) == [pytest.approx(0.7), pytest.approx(0.75)]
    assert bar_height(0.0) == BAR_MIN and bar_height(1.0) == BAR_MAX
    assert bar_height(-1) == BAR_MIN and bar_height(7) == BAR_MAX
    assert format_elapsed(0) == "0:00" and format_elapsed(65.9) == "1:05" and format_elapsed(-3) == "0:00"


class Comp:
    def __init__(self):
        self.props = {}

    def update(self, **props):
        self.props.update(props)


class FakeWindow:
    def __init__(self, calls):
        self.calls = calls

    def show(self):
        self.calls.append("show")

    def hide(self):
        self.calls.append("hide")


class FakeApp:
    def __init__(self):
        self.pages = {}

    def page(self, route):
        return lambda fn: self.pages.setdefault(route, fn)

    def batch(self):
        return contextlib.nullcontext()


def make(levels=None):
    calls = []
    now = [10.0]
    ov = Overlay(FakeApp(), levels or (lambda n: [0.0] * n), clock=lambda: now[0])
    ov._window = FakeWindow(calls)
    ov.dot, ov.label, ov.meter, ov.loader, ov.timer = (Comp() for _ in range(5))
    ov.bars = [Comp() for _ in range(BARS)]
    ov._shown_heights = [BAR_MIN] * BARS
    return ov, calls, now


def test_registers_its_page():
    ov, _, _ = make()
    assert "/overlay" in ov.app.pages


def test_shows_once_and_switches_phases():
    ov, calls, _ = make()
    ov.show(STARTING)
    assert ov.label.props["text"] == "Starting…" and ov.meter.props["visible"] is True
    ov.show(LISTENING)
    assert ov.label.props["text"] == "Recording" and ov.dot.props["styles"] == dot_style("red.6")
    ov.show(TRANSCRIBING)
    assert ov.meter.props["visible"] is False and ov.loader.props["visible"] is True
    assert calls == ["show"]  # one show for the whole dictation
    ov.hide()
    ov.hide()
    assert calls == ["show", "hide"]


def test_disabled_without_a_window_or_before_the_page_loaded():
    ov, calls, _ = make()
    ov._window = None
    ov.show(LISTENING)
    ov.hide()
    assert calls == []
    ov, calls, _ = make()
    ov.label = None  # page not built yet
    ov.show(LISTENING)
    assert calls == []


def test_tick_draws_levels_and_timer_only_while_recording():
    ov, _, now = make(levels=lambda n: [1.0] * n)
    ov.show(LISTENING)
    now[0] += 3.2
    ov._tick()
    assert all(b.props["styles"] == bar_style(bar_height(0.7)) for b in ov.bars)
    assert ov.timer.props["text"] == "0:03"
    ov.show(TRANSCRIBING)
    now[0] += 60
    ov._tick()
    assert ov.timer.props["text"] == "0:03"


def test_a_new_dictation_resets_meter_and_timer():
    ov, _, now = make(levels=lambda n: [1.0] * n)
    ov.show(LISTENING)
    now[0] += 5
    ov._tick()
    ov.hide()
    ov.show(STARTING)
    assert ov.timer.props["text"] == "0:00"
    assert all(b.props["styles"] == bar_style(BAR_MIN) for b in ov.bars)


def test_window_errors_are_logged_not_raised():
    ov, _, _ = make()

    class Broken:
        def show(self):
            raise RuntimeError("runtime gone")

        def hide(self):
            raise RuntimeError("runtime gone")

    ov._window = Broken()
    ov.show(LISTENING)
    ov.hide()


class Ran:
    def __init__(self, stdout="", error=None):
        self.stdout, self.error, self.calls = stdout, error, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.error:
            raise self.error
        return self


X = {"DISPLAY": ":1", "PATH": "/usr/bin:/bin"}


@pytest.mark.skipif(sys.platform != "linux", reason="xrdb (X11)")
def test_display_scale_from_xft_dpi():
    assert display_scale(X, run=Ran("Xft.antialias:\t1\nXft.dpi:\t144\n")) == 1.5
    assert display_scale(X, run=Ran("Xft.dpi:\t96\n")) == 1.0
    assert display_scale(X, run=Ran("Xft.dpi:\t48\n")) == 1.0  # never shrink
    assert display_scale(X, run=Ran("Xft.dpi:\t9999\n")) == 4.0


def test_display_scale_unknown_is_one():
    assert display_scale(X, run=Ran("")) == 1.0
    assert display_scale(X, run=Ran("Xft.dpi:\tlots\n")) == 1.0
    assert display_scale(X, run=Ran(error=OSError("gone"))) == 1.0
    assert display_scale({"PATH": "/usr/bin:/bin"}, run=Ran("Xft.dpi: 144")) == 1.0  # no X display


def test_sizes_are_relative_to_the_window_height():
    assert vh(56) == "100.00vh" and vh(14) == "25.00vh"
    assert bar_style(26)["height"] == vh(26) and "px" not in str(bar_style(3)) + str(dot_style("red.6"))


def test_tail_keeps_the_newest_words():
    from stt.overlay import tail

    assert tail("  hello   world ") == "hello world"
    long = " ".join(f"word{i}" for i in range(200))
    shown = tail(long, 50)
    assert shown.startswith("…word") and shown.endswith("word199") and len(shown) <= 51
    assert tail("x" * 80, 50) == "…" + "x" * 50  # no space to cut at: cut anywhere


def live(levels=None):
    ov, calls, now = make(levels)
    ov.live, ov.height = True, 100
    ov.words = Comp()
    return ov, calls, now


def test_live_text_replaces_the_meter_and_resets_per_dictation():
    ov, _, _ = live()
    ov.set_text("ignored while hidden")
    assert ov.words.props == {}
    ov.show(STARTING)
    assert ov.words.props["text"] == "Speak now…" and ov.meter.props["visible"] is True
    ov.show(LISTENING)
    ov.set_text(" Testing one")
    assert ov.words.props == {"text": "Testing one", "c": "gray.0"}
    assert ov.meter.props["visible"] is False
    ov.set_text("")  # never blanks the words
    assert ov.words.props["text"] == "Testing one"
    ov.show(TRANSCRIBING)
    ov.set_text("Testing one, two.")  # the final words still arrive while transcribing
    assert ov.words.props["text"] == "Testing one, two."
    ov.hide()
    ov.show(STARTING)
    assert ov.words.props["text"] == "Speak now…" and ov.meter.props["visible"] is True


def test_compact_layout_ignores_text():
    ov, _, _ = make()
    ov.show(LISTENING)
    ov.set_text("hello")
    assert ov.meter.props["visible"] is True


class Handle:
    def __init__(self, log):
        self.log = log

    def close(self):
        self.log.append("close")
        return type("P", (), {"result": lambda self, timeout: None})()


def test_reopen_replaces_the_window_only_when_the_layout_changes():
    ov, _, _ = make()
    opened = []

    def fake_open(scale, live):
        opened.append((scale, live))
        ov.live, ov._window = live, FakeWindow([])

    ov._open = fake_open
    closed = []
    ov._handle, ov.scale, ov._thread = Handle(closed), 1.5, object()
    ov.reopen(live=False)
    assert opened == [] and closed == []
    ov.reopen(live=True)
    assert closed == ["close"] and opened == [(1.5, True)]
    ov.show(STARTING)  # (fake page still attached) shown: no reopen while visible
    ov.reopen(live=False)
    assert opened == [(1.5, True)]


def test_live_sizes_use_the_live_window_height():
    assert vh(100, 100) == "100.00vh" and vh(14, 100) == "14.00vh"
    assert bar_style(26, 100)["height"] == "26.00vh"
