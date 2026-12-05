"""Recorder with a fake sounddevice module (no microphone needed)."""

import io
import threading
import wave

import pytest

from stt import AppError
from stt.recorder import Recorder


class CallbackStop(Exception):
    pass


class FakeStream:
    def __init__(self, sd, samplerate, channels, dtype, callback, finished_callback):
        self.sd, self.rate, self.channels = sd, samplerate, channels
        self.callback, self.finished = callback, finished_callback
        self.stopped = threading.Event()
        self.closed = False
        sd.streams.append(self)

    def start(self):
        if self.sd.fail_open:
            raise RuntimeError("device busy")

    def feed(self, frames: int, value: int = 1000):
        """Deliver one block as PortAudio would; returns False if the stream stopped."""
        block = value.to_bytes(2, "little", signed=True) * frames * self.channels
        try:
            self.callback(memoryview(block), frames, None, None)
        except CallbackStop:
            self.stopped.set()
            self.finished()
            return False
        return True

    def stop(self):
        if not self.stopped.is_set():
            self.stopped.set()
            self.finished()

    def close(self):
        self.closed = True


class FakeSD:
    CallbackStop = CallbackStop

    def __init__(self, supported=((16000, 1),), native=44100, max_ch=2):
        self.supported, self.native, self.max_ch = set(supported), native, max_ch
        self.streams: list[FakeStream] = []
        self.fail_open = False

    def query_devices(self, kind):
        return {"name": "Fake Mic", "default_samplerate": self.native, "max_input_channels": self.max_ch}

    def check_input_settings(self, channels, dtype, samplerate):
        if (samplerate, channels) not in self.supported:
            raise ValueError("unsupported")

    def RawInputStream(self, **kw):  # noqa: N802 (sounddevice's name)
        return FakeStream(
            self, kw["samplerate"], kw["channels"], kw["dtype"], kw["callback"], kw["finished_callback"]
        )


def read_wav(data: bytes):
    with wave.open(io.BytesIO(data)) as w:
        return w.getframerate(), w.getnchannels(), w.getsampwidth(), w.readframes(w.getnframes())


def test_records_16k_mono_wav():
    sd = FakeSD()
    rec = Recorder(sd=sd)
    stops, audio = [], []
    heard = threading.Event()
    rec.start(on_stop=stops.append, on_audio=lambda: (audio.append(1), heard.set()))
    assert rec.active
    for _ in range(10):
        sd.streams[0].feed(800)  # 10 x 50 ms
    assert heard.wait(5)
    rate, ch, width, frames = read_wav(rec.stop())
    assert (rate, ch, width, len(frames)) == (16000, 1, 2, 8000 * 2)
    assert not rec.active and sd.streams[0].closed
    assert stops == []  # our own stop does not call on_stop
    assert audio == [1]  # first audio reported exactly once


def test_falls_back_to_native_stereo():
    sd = FakeSD(supported={(44100, 2)})
    rec = Recorder(sd=sd)
    rec.start(on_stop=lambda r: None)
    sd.streams[0].feed(44100)
    rate, ch, _, _ = read_wav(rec.stop())
    assert (rate, ch) == (44100, 2)


def test_no_usable_format():
    with pytest.raises(AppError, match="no usable 16-bit format"):
        Recorder(sd=FakeSD(supported=set())).start(on_stop=lambda r: None)


def test_open_failure_is_reported():
    sd = FakeSD()
    sd.fail_open = True
    rec = Recorder(sd=sd)
    with pytest.raises(AppError, match="Cannot open the microphone: device busy"):
        rec.start(on_stop=lambda r: None)
    assert not rec.active


def test_too_short_is_refused():
    sd = FakeSD()
    rec = Recorder(sd=sd)
    rec.start(on_stop=lambda r: None)
    sd.streams[0].feed(1600)  # 0.1 s
    with pytest.raises(AppError, match="too short"):
        rec.stop()
    assert not rec.active


def test_limit_stops_stream_and_reports_once():
    sd = FakeSD()
    rec = Recorder(sd=sd, max_seconds=1)
    got = threading.Event()
    reasons = []
    rec.start(on_stop=lambda r: (reasons.append(r), got.set()))
    while sd.streams[0].feed(1000):
        pass
    assert got.wait(5)
    _, _, _, frames = read_wav(rec.stop())
    assert len(frames) <= 16000 * 2
    assert len(frames) >= 16000 * 2 - 2 * 1000
    assert reasons == ["limit"]


def test_device_loss_reports_device():
    sd = FakeSD()
    rec = Recorder(sd=sd)
    got = threading.Event()
    reasons = []
    rec.start(on_stop=lambda r: (reasons.append(r), got.set()))
    sd.streams[0].feed(8000)
    sd.streams[0].stop()  # the stream ends without our stop(): device gone
    assert got.wait(5)
    assert reasons == ["device"]
    assert len(read_wav(rec.stop())[3]) == 16000


def test_start_twice_refused():
    rec = Recorder(sd=FakeSD())
    rec.start(on_stop=lambda r: None)
    with pytest.raises(AppError, match="already running"):
        rec.start(on_stop=lambda r: None)
    rec.cancel()
    assert not rec.active


def test_level_of_silence_quiet_and_full_scale():
    from stt.recorder import level_of

    def block(value):
        return value.to_bytes(2, "little", signed=True) * 800

    assert level_of(b"") == 0.0
    assert level_of(block(0)) == 0.0
    assert level_of(block(32767)) == pytest.approx(1.0, abs=0.001)
    assert level_of(block(33)) == pytest.approx(0.0, abs=0.01)  # -60 dBFS: the floor
    assert level_of(block(1036)) == pytest.approx(0.5, abs=0.01)  # -30 dBFS
    assert level_of(block(1036) + b"\x01") == level_of(block(1036))  # odd trailing byte ignored


def test_levels_follow_the_blocks_and_reset_on_start():
    sd = FakeSD()
    rec = Recorder(sd=sd)
    assert rec.levels(4) == [0.0, 0.0, 0.0, 0.0]
    rec.start(on_stop=lambda r: None)
    sd.streams[0].feed(800, value=0)
    sd.streams[0].feed(800, value=32767)
    levels = rec.levels(4)
    assert levels[:2] == [0.0, 0.0]  # padded at the front: newest is last
    assert levels[2] == 0.0 and levels[3] == pytest.approx(1.0, abs=0.001)
    rec.cancel()
    rec.start(on_stop=lambda r: None)
    assert rec.levels(2) == [0.0, 0.0]
    rec.cancel()


def test_block_feed_delivers_every_block_before_stop_returns():
    sd = FakeSD()
    rec = Recorder(sd=sd)
    got = []
    rec.start(on_stop=lambda r: None, on_block=got.append)
    for v in range(1, 9):
        sd.streams[0].feed(800, value=v * 100)  # 8 x 50 ms = 0.4 s
    wav = rec.stop()
    assert len(got) == 8  # all fed by the time stop() returned
    assert b"".join(got) == read_wav(wav)[3]  # 16 kHz mono: unchanged bytes


def test_block_feed_errors_do_not_stop_the_recording():
    sd = FakeSD()
    rec = Recorder(sd=sd)

    def broken(block):
        raise RuntimeError("session gone")

    rec.start(on_stop=lambda r: None, on_block=broken)
    for _ in range(8):
        sd.streams[0].feed(800)
    assert read_wav(rec.stop())[0] == 16000


def test_conversion_to_16k_mono():
    import numpy as np

    from stt.recorder import to_pcm16_mono_16k

    stereo = np.array([[100, 300]] * 4410, dtype="<i2").tobytes()  # 0.1 s at 44.1 kHz
    out = np.frombuffer(to_pcm16_mono_16k(stereo, 44100, 2), dtype="<i2")
    assert len(out) == 1600 and set(out.tolist()) == {200}
    mono16 = np.arange(100, dtype="<i2").tobytes()
    assert to_pcm16_mono_16k(mono16, 16000, 1) == mono16
    assert to_pcm16_mono_16k(b"", 48000, 1) == b""
