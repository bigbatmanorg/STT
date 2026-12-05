"""The four recognition modes behind one interface, and the model download job.

source remote + normal     stt.transcribe (one upload after recording)
source remote + realtime   stt.realtime.RemoteRealtime (WebSocket while recording)
source local  + normal     stt.local.LocalEngine.transcribe
source local  + realtime   stt.local.LocalStream
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import AppError
from .config import Config
from .local import LocalEngine
from .models import Cancelled, ModelManager, gb
from .realtime import RemoteRealtime

log = logging.getLogger("stt.engines")

SILENCE_PCM = b"\x00\x00" * 16000  # 1 s, PCM16 16 kHz mono


class Engines:
    def __init__(
        self,
        models: ModelManager,
        remote: Callable[[Config, bytes], str],
        local: LocalEngine | None = None,
        realtime: Callable[..., Any] = RemoteRealtime,
    ):
        self.models = models
        self.remote = remote
        self.local = local or LocalEngine(models)
        self.realtime = realtime
        self._prepare_lock = threading.Lock()

    def transcribe(self, cfg: Config, wav: bytes) -> str:
        if cfg.source == "local":
            return self.local.transcribe(cfg, wav)
        return self.remote(cfg, wav)

    def open_stream(
        self, cfg: Config, on_text: Callable[[str], None], on_error: Callable[[str], None]
    ) -> Any:
        if cfg.source == "local":
            return self.local.open_stream(cfg, on_text, on_error)
        return self.realtime(cfg, on_text, on_error)

    def prepare(self, cfg: Config) -> None:
        """Load the local recognizer the settings need (or free it) in the background,
        so the first dictation does not wait for it. Failures show at dictation."""

        def run() -> None:
            with self._prepare_lock:
                try:
                    if cfg.source == "local" and self.models.installed():
                        self.local.preload(cfg.realtime)
                    else:
                        self.local.unload()
                except AppError as exc:
                    log.warning("preloading the local model failed: %s", exc)

        threading.Thread(target=run, name="stt-preload", daemon=True).start()

    def test(self, cfg: Config, wav: bytes) -> str:
        """Run the configured mode on one second of silence; a message for Settings."""
        if cfg.realtime:
            errors: list[str] = []
            session = self.open_stream(cfg, lambda text: None, errors.append)
            session.start()
            session.feed(SILENCE_PCM)
            text = session.finish()
        else:
            text = self.transcribe(cfg, wav)
        where = "The local model" if cfg.source == "local" else "The server"
        kind = "real-time" if cfg.realtime else "normal"
        return f"{where} works ({kind} recognition). Text for one second of silence: {text!r}"


@dataclass(frozen=True)
class DownloadStatus:
    state: str  # missing, partial, downloading, installed, failed
    percent: float  # 0..100 of the current phase
    message: str


PHASES = {"download": "Downloading", "verify": "Checking", "install": "Installing"}


class ModelDownload:
    """One model install at a time in the background, reporting ``DownloadStatus``."""

    def __init__(self, models: ModelManager, on_status: Callable[[DownloadStatus], None]):
        self.models = models
        self.on_status = on_status
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last = -1.0
        self.error = ""

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> DownloadStatus:
        m = self.models.manifest
        if self.models.installed():
            return DownloadStatus("installed", 100.0, f"Installed ({gb(m.installed_size)} on disk).")
        have = self.models.partial_bytes()
        space = f"needs {gb(self.models.space_needed())} free disk space"
        percent = 100.0 * have / m.archive_size
        done = f"{gb(have)} of {gb(m.archive_size)} downloaded; finishing {space}."
        if self.error:
            return DownloadStatus("failed", percent, f"{self.error} {done if have else ''}".strip())
        if have:
            return DownloadStatus("partial", percent, done)
        return DownloadStatus("missing", 0.0, f"Not downloaded. Download {gb(m.archive_size)}; {space}.")

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._cancel.clear()
            self.error = ""
            self._last = -1.0
            self._thread = threading.Thread(target=self._run, name="stt-model-download", daemon=True)
            self._thread.start()

    def cancel(self) -> None:
        self._cancel.set()

    def remove(self) -> None:
        if self.running:
            raise AppError("Cancel the download first.")
        self.error = ""
        self.models.remove()
        self.on_status(self.status())

    def wait(self, timeout: float) -> bool:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return not self.running

    def _progress(self, phase: str, done: int, total: int) -> None:
        percent = 100.0 * done / total if total else 0.0
        if percent - self._last < 0.5 and done != total:  # at most ~200 updates per phase
            return
        self._last = percent if done != total else -1.0
        self.on_status(DownloadStatus("downloading", percent, f"{PHASES.get(phase, phase)}… {percent:.0f} %"))

    def _run(self) -> None:
        try:
            self.on_status(DownloadStatus("downloading", 0.0, "Starting the download…"))
            self.models.install(self._progress, self._cancel)
        except Cancelled:
            pass  # the status shows the partial download, resumed next time
        except AppError as exc:
            self.error = str(exc)
        except Exception as exc:  # report, never leave the panel stuck
            log.exception("model install failed")
            self.error = f"The model install failed: {type(exc).__name__}: {exc}."
        self.on_status(self.status())
