"""Remote real-time transcription over an OpenAI-style realtime WebSocket.

Protocol (checked against vLLM realtime ASR behind LiteLLM, 2026-12-05; shape in
tests/fixtures/realtime_transcription_session.json; first used in dictation4me):

  <- session.created          (session.type "transcription" for transcription sessions)
  -> session.update {model}
  -> input_audio_buffer.commit                (only for non-transcription sessions)
  -> input_audio_buffer.append {audio: base64 PCM16 16 kHz mono}   (repeated)
  -> input_audio_buffer.commit {final: true}
  <- ...transcription.delta {delta} ...  <- ...transcription.completed {transcript}
     (vLLM's own names: transcription.delta / transcription.done {text})

``LiveSession`` is the part shared with the local model (stt/local.py). For the
server, the session thread sends the queued audio and a reader thread receives.
On any failure the error is kept and reported; the text of that
recording is not pasted (decision D1, specs/SPEC.md).
"""

from __future__ import annotations

import base64
import json
import logging
import queue
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from . import AppError
from .config import Config

log = logging.getLogger("stt.realtime")

CONNECT_TIMEOUT = 8.0
FINAL_TIMEOUT = 30.0  # final text after the last audio
MAX_PENDING = 60 * 32000  # bytes of audio not yet sent (60 s): more is an error
SEND_BYTES = 3200  # send in ~100 ms messages
DELTA = ("transcription.delta", "conversation.item.input_audio_transcription.delta")
DONE = ("transcription.done", "conversation.item.input_audio_transcription.completed")
_CLOSE = object()


def realtime_url(base_url: str, model: str) -> str:
    """https://host/v1 -> wss://host/v1/realtime?model=<model>."""
    parts = urlsplit(base_url.strip().rstrip("/"))
    path = parts.path
    if path.endswith("/audio/transcriptions"):
        path = path[: -len("/audio/transcriptions")]
    scheme = "wss" if parts.scheme == "https" else "ws"
    return urlunsplit((scheme, parts.netloc, path.rstrip("/") + "/realtime", "model=" + model, ""))


class LiveSession:
    """One live dictation: ``start``, ``feed`` PCM16 16 kHz mono from the recorder's
    feeder thread, then ``finish`` (final text) or ``cancel``. Subclasses implement
    ``_run`` on the session thread and read the audio with ``_next_audio``.

    ``on_text(text)`` gets the growing text; ``on_error(message)`` is called once on
    a failure (not on cancel), and ``finish`` then raises the same message.
    """

    name = "real-time"
    backlog_message = "Real-time recognition is not keeping up with the audio."
    timeout_message = "Real-time recognition did not finish in time."

    def __init__(self, on_text: Callable[[str], None], on_error: Callable[[str], None]):
        self.on_text = on_text
        self.on_error = on_error
        self.text = ""
        self.final: str | None = None
        self.error = ""
        self._queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._pending = 0
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._cancelled = False
        self._thread = threading.Thread(target=self._main, name="stt-live", daemon=True)

    # ------------------------------------------------------------ caller side

    def start(self) -> None:
        self._thread.start()

    def feed(self, pcm: bytes) -> None:
        with self._lock:
            if self.error or self._done.is_set():
                return
            self._pending += len(pcm)
            over = self._pending > MAX_PENDING
        if over:
            self._fail(self.backlog_message)
            return
        self._queue.put(pcm)

    def finish(self, timeout: float) -> str:
        """End of the audio: wait for the final text. Raises AppError on failure."""
        self._queue.put(None)
        if not self._done.wait(timeout):
            self.cancel()
            raise AppError(self.timeout_message)
        if self.error:
            raise AppError(self.error)
        return (self.final if self.final is not None else self.text).strip()

    def cancel(self) -> None:
        """End the session without a result and without reporting an error."""
        with self._lock:
            self.error = self.error or "The real-time session was cancelled."
            self._cancelled = True
        self._done.set()
        self._queue.put(_CLOSE)
        self._abort()

    # ------------------------------------------------------------ session thread

    def _abort(self) -> None:
        """Unblock the session thread after a cancel (subclasses)."""

    def _fail(self, message: str) -> None:
        with self._lock:
            if self.error:
                return
            self.error = message
        log.warning("%s: %s", self.name, message)
        self.on_error(message)
        self._done.set()

    def _set_text(self, text: str) -> None:
        """Keep the raw text (deltas carry their spaces); report it when its words change."""
        changed = text.strip() != self.text.strip()
        self.text = text
        if changed:
            self.on_text(text.strip())

    def _next_audio(self) -> bytes | None:
        """The next block (None at the end); raises AppError after a cancel or failure."""
        item = self._queue.get()
        if item is _CLOSE or self.error:
            raise AppError(self.error or "The real-time session was cancelled.")
        if item is not None:
            with self._lock:
                self._pending -= len(item)
        return item

    def _main(self) -> None:
        try:
            self._run()
        except AppError as exc:
            self._fail(str(exc))
        except Exception as exc:
            self._fail(self._describe(exc))
        finally:
            self._done.set()

    def _run(self) -> None:
        raise NotImplementedError

    def _describe(self, exc: BaseException) -> str:
        return f"Real-time recognition failed: {type(exc).__name__}: {exc}"


def _connect(url: str, headers: dict[str, str]) -> Any:
    from websockets.sync.client import connect

    return connect(
        url, additional_headers=headers, open_timeout=CONNECT_TIMEOUT, max_size=4 << 20, proxy=None
    )


class RemoteRealtime(LiveSession):
    """A real-time session with the configured server."""

    backlog_message = "The real-time server is not keeping up with the audio."
    timeout_message = "The real-time server did not send the final text in time."

    def __init__(
        self,
        cfg: Config,
        on_text: Callable[[str], None],
        on_error: Callable[[str], None],
        connect: Callable[[str, dict[str, str]], Any] = _connect,
    ):
        super().__init__(on_text, on_error)
        self.cfg = cfg
        self._connect = connect
        self._ws: Any = None

    def finish(self, timeout: float | None = None) -> str:
        return super().finish(FINAL_TIMEOUT + CONNECT_TIMEOUT if timeout is None else timeout)

    def _abort(self) -> None:
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def _describe(self, exc: BaseException) -> str:
        return _describe(exc)

    def _run(self) -> None:
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {}
        ws = self._connect(realtime_url(self.cfg.base_url, self.cfg.model), headers)
        self._ws = ws
        with ws:
            first = _receive(ws, CONNECT_TIMEOUT)
            if first.get("type") != "session.created":
                raise AppError("The real-time server sent an unexpected first message.")
            ws.send(json.dumps({"type": "session.update", "model": self.cfg.model}))
            session = first.get("session") or {}
            if session.get("type") != "transcription" and session.get("object") != (
                "realtime.transcription_session"
            ):
                ws.send(json.dumps({"type": "input_audio_buffer.commit"}))  # vLLM starts streaming
            reader = threading.Thread(target=self._read, args=(ws,), name="stt-realtime-read", daemon=True)
            reader.start()
            self._send_audio(ws)
            reader.join(FINAL_TIMEOUT)
            if reader.is_alive():  # record it before closing, or the reader reports "closed"
                self._fail(self.timeout_message)

    def _send_audio(self, ws: Any) -> None:
        buffer = b""
        while True:
            item = self._next_audio()
            if item is not None:
                buffer += item
                if len(buffer) < SEND_BYTES:
                    continue
            if buffer:
                audio = base64.b64encode(buffer).decode()
                ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": audio}))
                buffer = b""
            if item is None:
                ws.send(json.dumps({"type": "input_audio_buffer.commit", "final": True}))
                return

    def _read(self, ws: Any) -> None:
        try:
            while True:
                message = _receive(ws, None)
                kind = message.get("type")
                if kind in DELTA:
                    self._set_text(self.text + (message.get("delta") or ""))
                elif kind in DONE:
                    self.final = message.get("transcript") or message.get("text") or self.text
                    return
                elif kind == "error":
                    detail = message.get("error")
                    text = detail.get("message") if isinstance(detail, dict) else detail
                    raise AppError(
                        "The real-time server reported an error" + (f": {str(text)[:160]}" if text else ".")
                    )
        except AppError as exc:
            self._fail(str(exc))
        except Exception as exc:
            self._fail(_describe(exc))


def _receive(ws: Any, timeout: float | None) -> dict[str, Any]:
    raw = ws.recv(timeout=timeout)
    try:
        message = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise AppError("The real-time server sent a message that is not JSON.") from exc
    if not isinstance(message, dict):
        raise AppError("The real-time server sent an unexpected message.")
    return message


def _describe(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status in (401, 403):
        return f"The real-time server rejected the API key (HTTP {status}). Check the key in Settings."
    if status == 404:
        return "The server has no real-time endpoint at this URL (HTTP 404). Check the base URL and model."
    if status:
        return f"The real-time server refused the connection (HTTP {status})."
    if isinstance(exc, TimeoutError):
        return "The real-time server did not respond in time."
    name = type(exc).__name__
    if name in ("ConnectionClosedError", "ConnectionClosedOK", "ConnectionClosed"):
        return "The real-time server closed the connection."
    if isinstance(exc, OSError):
        return f"Cannot connect to the real-time server: {exc.strerror or exc}. Check the base URL and the network."
    return f"Real-time transcription failed: {name}: {exc}"
