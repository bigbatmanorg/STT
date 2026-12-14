"""Microphones: the list for Settings and the capture backend for the recorder.

Linux with PipeWire or PulseAudio: audio comes from ``parec``, so the default is the
microphone chosen in the desktop's sound settings, Bluetooth headsets work, and a
specific source can be chosen by name. (PortAudio sees only raw ALSA cards there: it
recorded from the first card whatever the desktop's choice was.)

Elsewhere (Windows, no sound server): PortAudio through ``sounddevice``.

A backend has the part of the ``sounddevice`` module the recorder uses:
``query_devices``, ``check_input_settings``, ``RawInputStream``, ``CallbackStop``.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import APP_NAME, AppError

log = logging.getLogger("stt.mics")
RATE = 16000
PACTL_TIMEOUT = 3


@dataclass(frozen=True)
class Microphone:
    id: str  # stored in the settings; "" = the system default
    label: str


def _pactl(*args: str) -> str:
    try:
        done = subprocess.run(
            ["pactl", *args], capture_output=True, text=True, timeout=PACTL_TIMEOUT, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AppError(f"The sound server did not answer ({exc}).") from exc
    if done.returncode != 0:
        raise AppError(f"The sound server did not answer ({done.stderr.strip() or 'pactl failed'}).")
    return done.stdout


def sound_server() -> bool:
    """PipeWire or PulseAudio is running and its tools are installed."""
    if sys.platform != "linux" or not (shutil.which("parec") and shutil.which("pactl")):
        return False
    try:
        _pactl("info")
    except AppError:
        return False
    return True


def parse_sources(text: str) -> list[Microphone]:
    """``pactl -f json list sources`` -> microphones (monitors of outputs left out)."""
    found = []
    for source in json.loads(text or "[]"):
        name = str(source.get("name", ""))
        props = source.get("properties") or {}
        if not name or name.endswith(".monitor") or props.get("device.class") == "monitor":
            continue
        found.append(Microphone(name, str(source.get("description") or name)))
    return found


def pulse_sources() -> list[Microphone]:
    try:
        return parse_sources(_pactl("-f", "json", "list", "sources"))
    except ValueError as exc:
        raise AppError(f"Cannot read the list of microphones ({exc}).") from exc


def _sounddevice() -> Any:
    try:
        import sounddevice
    except (ImportError, OSError) as exc:
        raise AppError(
            "The audio library PortAudio is not available. "
            "On Debian/Ubuntu install it with: sudo apt install libportaudio2"
        ) from exc
    return sounddevice


def _portaudio_inputs(sd: Any) -> list[str]:
    names = [str(d["name"]) for d in sd.query_devices() if int(d["max_input_channels"]) > 0]
    return list(dict.fromkeys(names))


def list_microphones() -> list[Microphone]:
    """The choices for Settings; the first is always the system default."""
    if sound_server():
        mics = pulse_sources()
        try:
            default = _pactl("get-default-source").strip()
        except AppError:
            default = ""
        label = next((m.label for m in mics if m.id == default), "")
        return [Microphone("", f"System default ({label})" if label else "System default"), *mics]
    return [
        Microphone("", "System default"),
        *(Microphone(n, n) for n in _portaudio_inputs(_sounddevice())),
    ]


def backend(microphone: str) -> Any:
    """The capture backend for the stored choice ('' = system default)."""
    if sound_server():
        return PulseBackend(microphone)
    return PortAudioBackend(_sounddevice(), microphone)


def _missing(name: str) -> AppError:
    return AppError(
        f"The chosen microphone is not connected ({name}). Connect it or choose another in Settings."
    )


class CallbackStop(Exception):
    """Raised by the recorder's callback to end the stream (as in sounddevice)."""


class PulseBackend:
    CallbackStop = CallbackStop

    def __init__(self, source: str):
        self.source = source

    def query_devices(self, kind: str = "input") -> dict[str, Any]:
        mics = pulse_sources()
        if not mics:
            raise AppError("No microphone was found. Connect one and try again.")
        if self.source and all(m.id != self.source for m in mics):
            raise _missing(self.source)  # parec would silently record from the default
        return {"name": self.source or "default", "default_samplerate": RATE, "max_input_channels": 1}

    def check_input_settings(self, **settings: Any) -> None:
        """The sound server converts to any format."""

    def RawInputStream(  # noqa: N802 (sounddevice's name)
        self,
        samplerate: int,
        channels: int,
        dtype: str,
        callback: Callable[..., None],
        finished_callback: Callable[[], None],
    ) -> PulseStream:
        return PulseStream(self.source, samplerate, channels, callback, finished_callback)


class PulseStream:
    """``parec`` as a stream of int16 blocks (30 ms each)."""

    def __init__(
        self,
        source: str,
        rate: int,
        channels: int,
        callback: Callable[..., None],
        finished: Callable[[], None],
    ):
        self._argv = [
            "parec",
            "--raw",
            "--format=s16le",
            f"--rate={rate}",
            f"--channels={channels}",
            "--latency-msec=30",
            f"--client-name={APP_NAME}",
            *([f"--device={source}"] if source else []),
        ]
        self._frame = 2 * channels
        self._callback = callback
        self._finished = finished
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._proc = subprocess.Popen(self._argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._thread = threading.Thread(target=self._read, name="stt-parec", daemon=True)
        self._thread.start()

    def _read(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        fd, rest = proc.stdout.fileno(), b""
        try:
            while data := os.read(fd, 65536):
                data = rest + data
                whole = len(data) - len(data) % self._frame
                data, rest = data[:whole], data[whole:]
                if data:
                    self._callback(data, len(data) // self._frame, None, None)
        except CallbackStop:
            pass
        except Exception:
            log.exception("reading the microphone failed")
        finally:
            if proc.poll() is None:
                proc.terminate()
            self._finished()

    def stop(self) -> None:
        proc, thread = self._proc, self._thread
        if proc is not None and proc.poll() is None:
            proc.terminate()
        if thread is not None and thread is not threading.current_thread():
            thread.join(3)
        if proc is not None:
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()

    def close(self) -> None:
        proc = self._proc
        if proc is not None and proc.stdout is not None:
            proc.stdout.close()


class PortAudioBackend:
    """``sounddevice`` with the chosen input device (by name; '' = its default)."""

    def __init__(self, sd: Any, name: str):
        self._sd = sd
        self.name = name
        self.CallbackStop = sd.CallbackStop

    def _device(self) -> int | None:
        if not self.name:
            return None
        for index, dev in enumerate(self._sd.query_devices()):
            if dev["name"] == self.name and int(dev["max_input_channels"]) > 0:
                return index
        raise _missing(self.name)

    def query_devices(self, kind: str = "input") -> Any:
        return self._sd.query_devices(self._device(), kind)

    def check_input_settings(self, **settings: Any) -> None:
        self._sd.check_input_settings(device=self._device(), **settings)

    def RawInputStream(self, **settings: Any) -> Any:  # noqa: N802
        return self._sd.RawInputStream(device=self._device(), **settings)
