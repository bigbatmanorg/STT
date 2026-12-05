"""Local engine with a fake sherpa-onnx module; the real model runs in a slow test if installed."""

import os
import threading
import wave
from pathlib import Path

import numpy as np
import pytest

from stt import AppError
from stt.config import Config
from stt.local import LocalEngine, language_option, wav_to_float
from stt.models import ModelPaths
from stt.recorder import wav_bytes

WORDS = ["hello", "world", "again"]


class FakeModels:
    def __init__(self, installed=True):
        self.installed = installed

    def paths(self):
        if not self.installed:
            raise AppError("The local model is not installed. Open Settings and press Download model.")
        p = Path("/models/x")
        return ModelPaths(
            p, p / "off.onnx", p / "str.onnx", p / "dec.onnx", p / "join.onnx", p / "tokens.txt"
        )


class Result:
    def __init__(self, text):
        self.text = text


class OfflineStream:
    def __init__(self):
        self.options, self.samples = {}, None

    def set_option(self, key, value):
        self.options[key] = value

    def accept_waveform(self, rate, samples):
        assert rate == 16000 and samples.dtype == np.float32
        self.samples = samples

    @property
    def result(self):
        return Result(f" {len(self.samples)} samples {self.options['language']} ")


class Offline:
    def __init__(self, **kw):
        self.kw = kw

    def create_stream(self):
        return OfflineStream()

    def decode_stream(self, stream):
        pass


class OnlineStream:
    def __init__(self):
        self.options, self.samples, self.finished = {}, 0, False

    def set_option(self, key, value):
        self.options[key] = value

    def accept_waveform(self, rate, samples):
        assert rate == 16000 and samples.dtype == np.float32
        self.samples += len(samples)

    def input_finished(self):
        self.finished = True


class Online:
    """One word per 0.5 s of audio; the last word appears only after input_finished."""

    def __init__(self, **kw):
        self.kw = kw
        self.decoded = 0

    def create_stream(self):
        return OnlineStream()

    def is_ready(self, stream):
        return self.decoded < stream.samples // 8000 or (stream.finished and self.decoded < len(WORDS))

    def decode_stream(self, stream):
        self.decoded += 1

    def get_result_all(self, stream):
        return Result(" " + " ".join(WORDS[: min(self.decoded, len(WORDS))]))


class FakeSherpa:
    def __init__(self, fail=False):
        self.fail, self.built = fail, []
        outer = self

        class OfflineRecognizer:
            @staticmethod
            def from_transducer(**kw):
                if outer.fail:
                    raise RuntimeError("bad model file")
                outer.built.append(("offline", kw))
                return Offline(**kw)

        class OnlineRecognizer:
            @staticmethod
            def from_transducer(**kw):
                outer.built.append(("online", kw))
                return Online(**kw)

        self.OfflineRecognizer, self.OnlineRecognizer = OfflineRecognizer, OnlineRecognizer


def pcm(seconds, rate=16000, channels=1):
    return (np.ones(int(seconds * rate) * channels, dtype="<i2") * 1000).tobytes()


def test_language_option():
    assert [language_option(x) for x in ("", "en", "cs", "de")] == ["auto", "en", "cs", "auto"]


def test_wav_to_float_resamples_to_16k_mono():
    samples = wav_to_float(wav_bytes(pcm(0.5, 44100, 2), 44100, 2))
    assert samples.dtype == np.float32 and len(samples) == 8000
    assert samples[0] == pytest.approx(1000 / 32768)
    with pytest.raises(AppError, match="cannot be read"):
        wav_to_float(b"not a wav")


def test_normal_mode_loads_only_the_offline_recognizer():
    sherpa = FakeSherpa()
    engine = LocalEngine(FakeModels(), threads=2, sherpa=sherpa)
    text = engine.transcribe(Config(source="local", language="cs"), wav_bytes(pcm(1), 16000, 1))
    assert text == "16000 samples cs"
    kind, kw = sherpa.built[0]
    assert kind == "offline" and kw["model_type"] == "nemo_transducer" and kw["num_threads"] == 2
    assert kw["encoder"].endswith("off.onnx") and kw["feature_dim"] == 128 and kw["provider"] == "cpu"
    assert engine.loaded == {"normal"}
    engine.transcribe(Config(source="local"), wav_bytes(pcm(1), 16000, 1))
    assert len(sherpa.built) == 1  # loaded once


def test_switching_mode_frees_the_other_recognizer():
    engine = LocalEngine(FakeModels(), sherpa=FakeSherpa())
    engine.preload(realtime=False)
    assert engine.loaded == {"normal"}
    engine.preload(realtime=True)
    assert engine.loaded == {"realtime"}
    engine.unload()
    assert engine.loaded == set()


def test_not_installed_and_broken_model_are_clear_errors():
    with pytest.raises(AppError, match="not installed"):
        LocalEngine(FakeModels(installed=False), sherpa=FakeSherpa()).preload(realtime=False)
    with pytest.raises(AppError, match="could not be loaded for normal recognition.*bad model file"):
        LocalEngine(FakeModels(), sherpa=FakeSherpa(fail=True)).preload(realtime=False)


def test_stream_shows_growing_text_and_returns_the_final_text():
    sherpa = FakeSherpa()
    engine = LocalEngine(FakeModels(), sherpa=sherpa)
    texts, errors = [], []
    session = engine.open_stream(
        Config(source="local", realtime=True, language="en"), texts.append, errors.append
    )
    session.start()
    audio = pcm(1.2)
    for i in range(0, len(audio), 640):
        session.feed(audio[i : i + 640])
    assert session.finish(timeout=10) == "hello world again"
    assert texts == ["hello", "hello world", "hello world again"]
    assert errors == []
    kind, kw = sherpa.built[0]
    assert (
        kind == "online" and kw["encoder"].endswith("str.onnx") and kw["enable_endpoint_detection"] is False
    )


def test_stream_load_failure_is_reported_once():
    texts, errors = [], []
    session = LocalEngine(FakeModels(installed=False), sherpa=FakeSherpa()).open_stream(
        Config(source="local", realtime=True), texts.append, errors.append
    )
    session.start()
    session.feed(pcm(0.2))
    with pytest.raises(AppError, match="not installed"):
        session.finish(timeout=10)
    assert len(errors) == 1


def test_stream_cancel_reports_nothing():
    gate = threading.Event()
    sherpa = FakeSherpa()
    engine = LocalEngine(FakeModels(), sherpa=sherpa)
    errors = []
    session = engine.open_stream(Config(source="local", realtime=True), lambda t: gate.set(), errors.append)
    session.start()
    session.feed(pcm(0.6))
    assert gate.wait(10)
    session.cancel()
    session._thread.join(10)
    assert not session._thread.is_alive() and errors == []


# ---------------------------------------------------------------- real model

MODEL_ROOT = os.environ.get("STT_TEST_MODEL_ROOT")
CLIP = os.environ.get("STT_TEST_CLIP")  # a 16-bit WAV with English speech


@pytest.mark.skipif(not (MODEL_ROOT and CLIP), reason="set STT_TEST_MODEL_ROOT and STT_TEST_CLIP")
def test_real_model_normal_and_realtime():
    from stt.models import ModelManager

    models = ModelManager(Path(MODEL_ROOT))
    assert models.installed(), "STT_TEST_MODEL_ROOT does not hold the installed model"
    engine = LocalEngine(models)
    wav = Path(CLIP).read_bytes()
    normal = engine.transcribe(Config(source="local", language="en"), wav)
    assert len(normal.split()) >= 3

    with wave.open(CLIP) as w:
        from stt.recorder import to_pcm16_mono_16k

        audio = to_pcm16_mono_16k(w.readframes(w.getnframes()), w.getframerate(), w.getnchannels())
    texts, errors = [], []
    session = engine.open_stream(
        Config(source="local", realtime=True, language="en"), texts.append, errors.append
    )
    session.start()
    for i in range(0, len(audio), 640):
        session.feed(audio[i : i + 640])
    final = session.finish()
    assert errors == [] and len(texts) >= 2
    assert len(final.split()) >= 3
    assert engine.loaded == {"realtime"}
