import threading

import pytest

from stt import AppError
from stt.config import Config
from stt.controller import DELIVERING, LISTENING, PASTE_MIN_DELAY, STARTING, Controller, State

CFG = Config(base_url="https://stt.example.test/v1", paste_keys="ctrl+shift+v")


class FakeRecorder:
    def __init__(self, start_error=None, stop_error=None):
        self.active = False
        self.start_error, self.stop_error = start_error, stop_error
        self.on_stop = self.on_block = None
        self.cancelled = False

    def start(self, on_stop, on_audio=None, on_block=None):
        if self.start_error:
            raise AppError(self.start_error)
        self.active, self.on_stop, self.on_audio, self.on_block = True, on_stop, on_audio, on_block

    def stop(self):
        self.active = False
        if self.on_block is not None:
            self.on_block(b"PCM")  # the last block reaches the session before stop() returns
        if self.stop_error:
            raise AppError(self.stop_error)
        return b"WAV"

    def cancel(self):
        self.active, self.cancelled = False, True


class FakeDesktop:
    def __init__(self, paste_error=None):
        self.calls = []
        self.paste_error = paste_error

    def copy(self, text):
        self.calls.append(("copy", text))

    def paste(self, keys):
        self.calls.append(("paste", keys))
        if self.paste_error:
            raise AppError(self.paste_error)

    def close(self):
        pass


class Harness:
    def __init__(
        self, cfg=CFG, text="hello", transcribe_error=None, recorder=None, desktop=None, clock_step=0.0
    ):
        self.recorder = recorder or FakeRecorder()
        self.desktop = desktop or FakeDesktop()
        self.notes, self.states, self.sleeps, self.sent = [], [], [], []
        self.idle = threading.Event()
        self.now = 100.0
        self.clock_step = clock_step

        def transcribe(c, wav):
            self.sent.append((c, wav))
            if transcribe_error:
                raise AppError(transcribe_error)
            return text

        def on_state(state, message):
            self.states.append((state, message))
            if state is State.IDLE:
                self.idle.set()

        def clock():
            self.now += self.clock_step
            return self.now

        self.c = Controller(
            self.recorder,
            transcribe,
            lambda: self.desktop,
            lambda: cfg,
            on_state,
            self.notes.append,
            clock=clock,
            sleep=self.sleeps.append,
        )

    def cycle(self):
        self.c.toggle()
        assert self.c.state is State.RECORDING
        self.c.toggle()
        assert self.idle.wait(5)
        self.c._worker.join(5)


def test_full_cycle_copies_and_pastes():
    h = Harness()
    h.cycle()
    assert h.sent == [(CFG, b"WAV")]
    assert h.desktop.calls == [("copy", "hello"), ("paste", "ctrl+shift+v")]
    assert h.states[0] == (State.RECORDING, STARTING)
    assert [s for s, _ in h.states] == [
        State.RECORDING,
        State.TRANSCRIBING,
        State.TRANSCRIBING,  # DELIVERING
        State.IDLE,
    ]
    assert h.states[-1][1] == "Pasted 5 characters."
    assert h.notes == []
    assert h.sleeps == [pytest.approx(PASTE_MIN_DELAY)]  # fake clock did not advance


def test_first_audio_switches_to_listening_only_while_recording():
    h = Harness()
    h.c.toggle()
    h.recorder.on_audio()
    assert h.states == [(State.RECORDING, STARTING), (State.RECORDING, LISTENING)]
    h.c.toggle()
    assert h.idle.wait(5)
    h.c._worker.join(5)
    count = len(h.states)
    h.recorder.on_audio()  # late signal after the recording ended: ignored
    assert len(h.states) == count


def test_no_wait_when_transcription_took_long():
    h = Harness(clock_step=1.0)
    h.cycle()
    assert h.sleeps == []


def test_not_configured_does_not_record():
    h = Harness(cfg=Config())
    h.c.toggle()
    assert h.c.state is State.IDLE
    assert not h.recorder.active
    assert "not set up" in h.notes[0]


def test_microphone_error_is_reported():
    h = Harness(recorder=FakeRecorder(start_error="No microphone was found."))
    h.c.toggle()
    assert h.c.state is State.IDLE
    assert h.notes == ["No microphone was found."]


def test_too_short_recording_returns_to_idle():
    h = Harness(recorder=FakeRecorder(stop_error="The recording was too short; nothing was sent."))
    h.c.toggle()
    h.c.toggle()
    assert h.c.state is State.IDLE
    assert h.sent == []
    assert "too short" in h.notes[0]


def test_transcription_error_is_reported_and_nothing_pasted():
    h = Harness(transcribe_error="The server at h answered 500: boom.")
    h.cycle()
    assert h.desktop.calls == []
    assert h.notes == ["The server at h answered 500: boom."]
    assert h.c.state is State.IDLE


def test_empty_text_is_not_pasted():
    h = Harness(text="")
    h.cycle()
    assert h.desktop.calls == []
    assert h.notes == ["The server received the recording but returned no text."]


def test_paste_failure_keeps_clipboard():
    h = Harness(desktop=FakeDesktop(paste_error="Automatic paste was not allowed."))
    h.cycle()
    assert h.desktop.calls[0] == ("copy", "hello")
    assert h.notes[0].startswith("Copied to the clipboard, but paste failed")


def test_unexpected_error_does_not_leave_state_stuck():
    h = Harness()
    h.c.desktop = lambda: (_ for _ in ()).throw(RuntimeError("bug"))
    h.cycle()
    assert h.c.state is State.IDLE
    assert "Unexpected error: RuntimeError: bug" in h.notes[0]


def test_press_while_transcribing_is_ignored():
    gate = threading.Event()
    h = Harness()
    original = h.c.transcribe

    def slow(c, wav):
        gate.wait(5)
        return original(c, wav)

    h.c.transcribe = slow
    h.c.toggle()
    h.c.toggle()
    assert h.c.state is State.TRANSCRIBING
    h.c.toggle()
    assert "Still transcribing" in h.notes[0]
    gate.set()
    assert h.idle.wait(5)


def test_recording_limit_triggers_transcription():
    h = Harness()
    h.c.toggle()
    h.recorder.on_stop("limit")
    assert h.idle.wait(5)
    h.c._worker.join(5)
    assert "Maximum recording length" in h.notes[0]
    assert h.desktop.calls[0] == ("copy", "hello")


def test_shutdown_cancels_recording():
    h = Harness()
    h.c.toggle()
    h.c.shutdown()
    assert h.recorder.cancelled


def test_paste_waits_for_shortcut_release():
    order = []
    h = Harness()
    h.c.wait_released = lambda timeout: order.append(("released?", timeout)) or True
    original_paste = h.desktop.paste
    h.desktop.paste = lambda keys: (order.append(("paste", keys)), original_paste(keys))
    h.cycle()
    assert order == [("released?", 2.0), ("paste", "ctrl+shift+v")]


def test_delivering_is_reported_before_copy_and_paste():
    h = Harness()
    order = []
    h.desktop.copy = lambda text: order.append("copy")
    h.desktop.paste = lambda keys: order.append("paste")
    h.c.on_state = lambda state, message: (
        order.append((state, message)) or (h.idle.set() if state is State.IDLE else None)
    )
    h.cycle()
    assert order[:4] == [
        (State.RECORDING, STARTING),
        (State.TRANSCRIBING, ""),
        (State.TRANSCRIBING, DELIVERING),
        "copy",
    ]
    assert order[4:] == ["paste", (State.IDLE, "Pasted 5 characters.")]


def test_no_delivering_when_nothing_was_recognized():
    h = Harness(text="")
    h.cycle()
    assert (State.TRANSCRIBING, DELIVERING) not in h.states


# ---------------------------------------------------------------- real-time sessions

RT = Config(base_url="https://stt.example.test/v1", model="asr-realtime", realtime=True)


class FakeSession:
    def __init__(self, cfg, on_text, on_error, final="live text", error=None):
        self.cfg, self.on_text, self.on_error = cfg, on_text, on_error
        self.final, self.error = final, error
        self.fed, self.events = [], []

    def start(self):
        self.events.append("start")

    def feed(self, pcm):
        self.fed.append(pcm)

    def finish(self):
        self.events.append("finish")
        if self.error:
            raise AppError(self.error)
        return self.final

    def cancel(self):
        self.events.append("cancel")


def realtime_harness(cfg=RT, **session_kw):
    h = Harness(cfg=cfg)
    h.sessions, h.texts = [], []

    def open_stream(c, on_text, on_error):
        s = FakeSession(c, on_text, on_error, **session_kw)
        h.sessions.append(s)
        return s

    h.c.open_stream, h.c.on_text = open_stream, h.texts.append
    return h


def test_realtime_pastes_the_session_text_and_shows_live_words():
    h = realtime_harness()
    h.c.toggle()
    s = h.sessions[0]
    assert s.events == ["start"] and h.recorder.on_block == s.feed
    s.on_text("live")
    h.c.toggle()
    assert h.idle.wait(5)
    h.c._worker.join(5)
    assert s.fed == [b"PCM"] and s.events == ["start", "finish"]
    assert h.sent == []  # no batch transcription
    assert h.desktop.calls == [("copy", "live text"), ("paste", "ctrl+v")]
    assert h.texts == ["live"]
    s.on_text("late")  # after delivery: not shown
    assert h.texts == ["live"]


def test_realtime_failure_while_recording_stops_and_reports_only():
    h = realtime_harness()
    h.c.toggle()
    s = h.sessions[0]
    s.on_error("The real-time server closed the connection.")
    assert h.idle.wait(5)
    assert h.recorder.cancelled and h.c.state is State.IDLE
    assert h.notes == ["The real-time server closed the connection."]
    assert h.desktop.calls == []
    h.c.toggle()  # a new dictation starts normally
    assert h.c.state is State.RECORDING and len(h.sessions) == 2


def test_realtime_failure_at_the_end_is_reported_once_and_nothing_pasted():
    h = realtime_harness(error="The real-time server did not send the final text in time.")
    h.c.toggle()
    s = h.sessions[0]
    h.c.toggle()
    s.on_error("The real-time server did not send the final text in time.")  # also reported by finish()
    assert h.idle.wait(5)
    h.c._worker.join(5)
    assert h.notes == ["The real-time server did not send the final text in time."]
    assert h.desktop.calls == []


def test_realtime_session_is_cancelled_when_the_microphone_fails():
    h = realtime_harness()
    h.recorder.start_error = "No microphone was found."
    h.c.toggle()
    assert h.sessions[0].events == ["start", "cancel"]
    assert h.notes == ["No microphone was found."]


def test_realtime_session_is_cancelled_when_too_short():
    h = realtime_harness()
    h.recorder.stop_error = "The recording was too short; nothing was sent."
    h.c.toggle()
    h.c.toggle()
    assert h.sessions[0].events == ["start", "cancel"]
    assert h.c.state is State.IDLE


def test_settings_changed_while_recording_do_not_change_the_running_dictation():
    current = [RT]
    h = realtime_harness()
    h.c.config = lambda: current[0]
    h.c.toggle()
    current[0] = CFG  # switched to normal mode mid-recording
    h.c.toggle()
    assert h.idle.wait(5)
    h.c._worker.join(5)
    assert h.sent == [] and h.desktop.calls[0] == ("copy", "live text")


def test_shutdown_cancels_the_session():
    h = realtime_harness()
    h.c.toggle()
    h.c.shutdown()
    assert h.sessions[0].events == ["start", "cancel"]
