"""On-device recognition with the downloaded Nemotron model through sherpa-onnx.

Runtime contract (verified with the patched sherpa-onnx 2.0.3 wheel, see
packaging/sherpa-onnx/; first worked out in dictation4me-lite):

* normal: ``OfflineRecognizer`` (model_type "nemo_transducer"), one stream per
  recording, language set with ``stream.set_option("language", ...)``;
* real-time: ``OnlineRecognizer`` with the streaming encoder, one stream per
  dictation; after each block ``while is_ready: decode_stream`` and the text from
  ``get_result_all``; at the end ``input_finished()`` and the same drain.

Each recognizer holds about 1 GB, so only the one the current mode needs is
kept loaded. Loading takes a few seconds: the service preloads it at start and
after the settings change.
"""

from __future__ import annotations

import io
import logging
import os
import threading
import wave
from collections.abc import Callable
from typing import Any

from . import AppError
from .config import Config
from .models import ModelManager
from .realtime import LiveSession
from .recorder import RATE_16K, to_pcm16_mono_16k

log = logging.getLogger("stt.local")

FEATURE_DIM = 128
STEP_BYTES = 3200  # decode every 100 ms of audio
FINISH_TIMEOUT = 120.0  # the last blocks may still be queued when the user stops
LANGUAGES = ("en", "cs")  # what the model's language prompt knows; others use "auto"


def language_option(language: str) -> str:
    return language if language in LANGUAGES else "auto"


def default_threads() -> int:
    return max(1, min(4, os.cpu_count() or 1))


def wav_to_float(wav: bytes) -> Any:
    """Any 16-bit WAV from the recorder -> float32 samples, 16 kHz mono."""

    try:
        with wave.open(io.BytesIO(wav)) as w:
            if w.getsampwidth() != 2:
                raise AppError("The recording is not 16-bit audio.")
            pcm = to_pcm16_mono_16k(w.readframes(w.getnframes()), w.getframerate(), w.getnchannels())
    except (wave.Error, EOFError) as exc:
        raise AppError(f"The recording cannot be read: {exc}") from exc
    return pcm_to_float(pcm)


def pcm_to_float(pcm: bytes) -> Any:
    import numpy as np

    return np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype="<i2").astype(np.float32) / 32768.0


def _sherpa() -> Any:
    try:
        import sherpa_onnx
    except ImportError as exc:
        raise AppError(f"The speech runtime (sherpa-onnx) cannot be loaded: {exc}. Reinstall STT.") from exc
    return sherpa_onnx


class LocalEngine:
    """The loaded recognizer for the current mode; safe to call from any thread."""

    def __init__(self, models: ModelManager, threads: int | None = None, sherpa: Any = None):
        self.models = models
        self.threads = threads or default_threads()
        self._sherpa = sherpa
        self._lock = threading.Lock()
        self._offline: Any = None
        self._online: Any = None

    @property
    def loaded(self) -> set[str]:
        return {n for n, r in (("normal", self._offline), ("realtime", self._online)) if r is not None}

    def preload(self, realtime: bool) -> None:
        """Load the recognizer for this mode and free the other one."""
        if realtime:
            self.online()
        else:
            self.offline()

    def unload(self) -> None:
        with self._lock:
            self._offline = self._online = None

    def offline(self) -> Any:
        with self._lock:
            self._online = None
            if self._offline is None:
                m = self.models.paths()
                self._offline = self._load(
                    "normal",
                    lambda s: s.OfflineRecognizer.from_transducer(
                        encoder=str(m.offline_encoder),
                        decoder=str(m.decoder),
                        joiner=str(m.joiner),
                        tokens=str(m.tokens),
                        num_threads=self.threads,
                        sample_rate=RATE_16K,
                        feature_dim=FEATURE_DIM,
                        decoding_method="greedy_search",
                        model_type="nemo_transducer",
                        provider="cpu",
                    ),
                )
            return self._offline

    def online(self) -> Any:
        with self._lock:
            self._offline = None
            if self._online is None:
                m = self.models.paths()
                self._online = self._load(
                    "real-time",
                    lambda s: s.OnlineRecognizer.from_transducer(
                        tokens=str(m.tokens),
                        encoder=str(m.streaming_encoder),
                        decoder=str(m.decoder),
                        joiner=str(m.joiner),
                        num_threads=self.threads,
                        sample_rate=RATE_16K,
                        feature_dim=FEATURE_DIM,
                        enable_endpoint_detection=False,
                        decoding_method="greedy_search",
                        provider="cpu",
                    ),
                )
            return self._online

    def _load(self, kind: str, build: Callable[[Any], Any]) -> Any:
        if self._sherpa is None:
            self._sherpa = _sherpa()
        try:
            return build(self._sherpa)
        except Exception as exc:
            log.exception("loading the %s recognizer failed", kind)
            raise AppError(
                f"The local model could not be loaded for {kind} recognition ({type(exc).__name__}: {exc}). "
                "Remove it in Settings and download it again."
            ) from exc

    def transcribe(self, cfg: Config, wav: bytes) -> str:
        samples = wav_to_float(wav)
        recognizer = self.offline()
        try:
            stream = recognizer.create_stream()
            stream.set_option("language", language_option(cfg.language))
            stream.accept_waveform(RATE_16K, samples)
            recognizer.decode_stream(stream)
            return str(stream.result.text).strip()
        except Exception as exc:
            raise AppError(f"Local recognition failed: {type(exc).__name__}: {exc}") from exc

    def open_stream(
        self, cfg: Config, on_text: Callable[[str], None], on_error: Callable[[str], None]
    ) -> LocalStream:
        return LocalStream(self, cfg.language, on_text, on_error)


class LocalStream(LiveSession):
    """A real-time session with the local model."""

    name = "local real-time"
    backlog_message = "Local recognition is not keeping up with the audio; this computer may be too slow."
    timeout_message = "Local recognition did not finish in time."

    def __init__(
        self,
        engine: LocalEngine,
        language: str,
        on_text: Callable[[str], None],
        on_error: Callable[[str], None],
    ):
        super().__init__(on_text, on_error)
        self.engine = engine
        self.language = language

    def finish(self, timeout: float | None = None) -> str:
        return super().finish(FINISH_TIMEOUT if timeout is None else timeout)

    def _describe(self, exc: BaseException) -> str:
        return f"Local recognition failed: {type(exc).__name__}: {exc}"

    def _run(self) -> None:
        recognizer = self.engine.online()  # waits for a preload still running
        stream = recognizer.create_stream()
        stream.set_option("language", language_option(self.language))

        def drain() -> None:
            while recognizer.is_ready(stream):
                recognizer.decode_stream(stream)
            self._set_text(str(recognizer.get_result_all(stream).text))

        buffer = b""
        while True:
            item = self._next_audio()
            if item is not None:
                buffer += item
                if len(buffer) < STEP_BYTES:
                    continue
            if buffer:
                stream.accept_waveform(RATE_16K, pcm_to_float(buffer))
                buffer = b""
                drain()
            if item is None:
                stream.input_finished()
                drain()
                self.final = self.text
                return
