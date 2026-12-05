"""Microphone capture into memory as 16-bit PCM, returned as a WAV file (bytes).

The PortAudio callback only appends the block under a lock. Audio never touches
the disk. Whisper endpoints accept any WAV sample rate and channel count, so the
device format is sent as is (16 kHz mono when the device offers it).
"""

from __future__ import annotations

import io
import logging
import math
import queue
import threading
import wave
from array import array
from collections import deque
from collections.abc import Callable
from typing import Any

from . import AppError

SAMPLE_WIDTH = 2  # int16
MAX_BYTES = 24 * 1024 * 1024  # OpenAI accepts uploads up to 25 MB
MAX_SECONDS = 600
MIN_SECONDS = 0.3
LEVEL_FLOOR_DB = -60.0  # shown as silence
LEVEL_HISTORY = 64  # blocks kept for the level meter
RATE_16K = 16000  # what real-time engines take: PCM16 mono
FEED_DRAIN_TIMEOUT = 10.0  # longest wait for the last blocks to reach the session

log = logging.getLogger("stt.recorder")


def to_pcm16_mono_16k(block: bytes, rate: int, channels: int) -> bytes:
    """Device format (int16, any rate, 1-2 channels) -> PCM16 mono 16 kHz."""
    import numpy as np

    samples = np.frombuffer(block[: len(block) - len(block) % (SAMPLE_WIDTH * channels)], dtype="<i2")
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if rate != RATE_16K and len(samples):
        count = max(1, round(len(samples) * RATE_16K / rate))
        samples = np.interp(np.linspace(0, len(samples) - 1, count), np.arange(len(samples)), samples)
    return np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()


def level_of(block: bytes) -> float:
    """Loudness of a block of int16 samples: 0.0 at -60 dBFS or below, 1.0 at full scale."""
    samples = array("h")
    samples.frombytes(block[: len(block) - len(block) % SAMPLE_WIDTH])
    if not samples:
        return 0.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    if rms < 1.0:
        return 0.0
    db = 20 * math.log10(rms / 32768)
    return min(1.0, max(0.0, (db - LEVEL_FLOOR_DB) / -LEVEL_FLOOR_DB))


def _sounddevice() -> Any:
    try:
        import sounddevice
    except (ImportError, OSError) as exc:
        raise AppError(
            "The audio library PortAudio is not available. "
            "On Debian/Ubuntu install it with: sudo apt install libportaudio2"
        ) from exc
    return sounddevice


def wav_bytes(pcm: bytes, rate: int, channels: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class Recorder:
    """One recording at a time from the system default input device.

    ``on_stop`` is called once, on a separate thread, when the recording ends by
    itself: ``"limit"`` (size or time limit) or ``"device"`` (device lost).
    """

    def __init__(
        self,
        sd: Any = None,
        max_bytes: int = MAX_BYTES,
        max_seconds: float = MAX_SECONDS,
    ):
        self._sd = sd
        self.max_bytes = max_bytes
        self.max_seconds = max_seconds
        self._lock = threading.Lock()
        self._stream: Any = None
        self._chunks: list[bytes] = []
        self._size = 0
        self._ended = ""  # why the stream ended by itself
        self._on_stop: Callable[[str], None] = lambda reason: None
        self._levels: deque[float] = deque(maxlen=LEVEL_HISTORY)
        self._feed: queue.SimpleQueue[bytes | None] | None = None
        self._feeder: threading.Thread | None = None
        self.rate = 0
        self.channels = 0

    @property
    def active(self) -> bool:
        return self._stream is not None

    def _format(self, sd: Any) -> tuple[int, int]:
        try:
            info = sd.query_devices(kind="input")
        except Exception as exc:
            raise AppError("No microphone was found. Connect one and try again.") from exc
        native = int(info["default_samplerate"])
        max_ch = max(1, min(2, int(info["max_input_channels"])))
        for rate, channels in dict.fromkeys([(16000, 1), (native, 1), (native, max_ch)]):
            try:
                sd.check_input_settings(channels=channels, dtype="int16", samplerate=rate)
                return rate, channels
            except Exception:
                continue
        raise AppError(f"The microphone '{info['name']}' offers no usable 16-bit format.")

    def start(
        self,
        on_stop: Callable[[str], None],
        on_audio: Callable[[], None] | None = None,
        on_block: Callable[[bytes], None] | None = None,
    ) -> None:
        """Open the microphone. ``on_audio`` is called once (on a separate thread)
        when the first audio arrives: some devices need ~0.5 s to wake up, and
        words spoken before that are lost."""
        if self.active:
            raise AppError("A recording is already running.")
        sd = self._sd or _sounddevice()
        self.rate, self.channels = self._format(sd)
        with self._lock:
            self._chunks, self._size, self._ended = [], 0, ""
            self._levels.clear()
        self._on_stop = on_stop
        limit = min(self.max_bytes, int(self.max_seconds * self.rate * self.channels * SAMPLE_WIDTH))
        feed: queue.SimpleQueue[bytes | None] | None = None
        if on_block is not None:
            feed = queue.SimpleQueue()
            rate, channels = self.rate, self.channels

            def feeder() -> None:
                while (block := feed.get()) is not None:
                    try:
                        on_block(to_pcm16_mono_16k(block, rate, channels))
                    except Exception:  # the session reports its own failures
                        log.exception("real-time audio feed failed")

            self._feeder = threading.Thread(target=feeder, name="stt-rec-feed", daemon=True)
            self._feed = feed
            self._feeder.start()

        def callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            data = bytes(indata)
            level = level_of(data)
            with self._lock:
                self._levels.append(level)
                room = limit - self._size
                if room <= 0:
                    return
                first = not self._chunks
                data = data[: room - room % (SAMPLE_WIDTH * self.channels)]
                self._chunks.append(data)
                self._size += len(data)
                full = self._size >= limit - SAMPLE_WIDTH * self.channels
            if feed is not None:
                feed.put(data)  # never block the audio callback; the feeder converts
            if first and on_audio is not None:
                threading.Thread(target=on_audio, name="stt-rec-audio", daemon=True).start()
            if full:
                self._end("limit")
                raise sd.CallbackStop

        def finished() -> None:
            # Called after stop(), after CallbackStop, and when the device fails.
            self._end("device")

        try:
            stream = sd.RawInputStream(
                samplerate=self.rate,
                channels=self.channels,
                dtype="int16",
                callback=callback,
                finished_callback=finished,
            )
            stream.start()
        except Exception as exc:
            raise AppError(f"Cannot open the microphone: {exc}") from exc
        self._stream = stream

    def _end(self, reason: str) -> None:
        with self._lock:
            if self._ended:
                return
            self._ended = reason
        threading.Thread(target=self._on_stop, args=(reason,), name="stt-rec-end", daemon=True).start()

    def _close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        with self._lock:
            self._ended = self._ended or "user"  # our own stop: no on_stop callback
        for step in (stream.stop, stream.close):
            try:
                step()
            except Exception:
                pass
        # Hand every recorded block to the real-time session before returning.
        feed, feeder, self._feed, self._feeder = self._feed, self._feeder, None, None
        if feed is not None and feeder is not None:
            feed.put(None)
            feeder.join(FEED_DRAIN_TIMEOUT)

    def stop(self) -> bytes:
        """Close the microphone and return the WAV. Raises AppError when too short."""
        if not self.active:
            raise AppError("No recording is running.")
        self._close()
        with self._lock:
            pcm = b"".join(self._chunks)
            self._chunks = []
        seconds = len(pcm) / (self.rate * self.channels * SAMPLE_WIDTH)
        if seconds < MIN_SECONDS:
            raise AppError("The recording was too short; nothing was sent.")
        return wav_bytes(pcm, self.rate, self.channels)

    def levels(self, count: int) -> list[float]:
        """The last ``count`` block levels (0..1), oldest first, zero-padded at the front."""
        with self._lock:
            recent = list(self._levels)[-count:] if count > 0 else []
        return [0.0] * (count - len(recent)) + recent

    def cancel(self) -> None:
        self._close()
        with self._lock:
            self._chunks = []
