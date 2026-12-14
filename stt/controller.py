"""Dictation state machine: idle -> recording -> transcribing -> idle."""

from __future__ import annotations

import enum
import threading
import time
from collections.abc import Callable
from typing import Protocol

from . import AppError
from .config import Config, validate
from .desktop import Desktop

# Keys of the user's shortcut may still be held right after the second press;
# never send the paste keystroke earlier than this after the press.
PASTE_MIN_DELAY = 0.4
RELEASE_TIMEOUT = 2.0  # longest wait for the global shortcut's keys to be released

# Messages of State.RECORDING: the microphone is opening / audio is arriving.
STARTING = "starting"
LISTENING = "listening"
# Message of State.TRANSCRIBING once the text is back, before copy and paste: the
# status window must be gone by then so the target window has keyboard focus.
DELIVERING = "delivering"


class State(enum.Enum):
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"


class RecorderLike(Protocol):
    @property
    def active(self) -> bool: ...

    def start(
        self,
        on_stop: Callable[[str], None],
        on_audio: Callable[[], None] | None = None,
        on_block: Callable[[bytes], None] | None = None,
    ) -> None: ...

    def stop(self) -> bytes: ...

    def cancel(self) -> None: ...


class SessionLike(Protocol):
    """A real-time recognition session (stt.realtime.LiveSession)."""

    def start(self) -> None: ...

    def feed(self, pcm: bytes) -> None: ...

    def finish(self) -> str: ...

    def cancel(self) -> None: ...


OpenStream = Callable[[Config, Callable[[str], None], Callable[[str], None]], SessionLike]


class Controller:
    """``on_state(state, message)`` reports every change; ``notify(message)`` reports
    errors and results the user must see; ``on_text(text)`` shows the words of a
    real-time session while it runs. All are called from worker threads.

    With ``Config.realtime`` the audio goes to a session from ``open_stream`` while
    recording, and its final text is pasted. If the session fails, the recording
    stops and the error is reported; nothing is pasted (decision D1)."""

    def __init__(
        self,
        recorder: RecorderLike,
        transcribe: Callable[[Config, bytes], str],
        desktop: Callable[[], Desktop],
        config: Callable[[], Config],
        on_state: Callable[[State, str], None],
        notify: Callable[[str], None],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        wait_released: Callable[[float], bool] = lambda timeout: True,
        open_stream: OpenStream | None = None,
        on_text: Callable[[str], None] = lambda text: None,
    ):
        self.open_stream = open_stream
        self.on_text = on_text
        self._run = 0  # id of the current dictation; callbacks of older ones are ignored
        self._cfg = Config()
        self._session: SessionLike | None = None
        self._live = False  # live text may still be shown
        self.recorder = recorder
        self.transcribe = transcribe
        self.desktop = desktop
        self.config = config
        self.on_state = on_state
        self.notify = notify
        self.clock = clock
        self.sleep = sleep
        self.wait_released = wait_released
        self.state = State.IDLE
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    def _set(self, state: State, message: str = "") -> None:
        self.state = state
        self.on_state(state, message)

    def toggle(self) -> None:
        with self._lock:
            if self.state is State.IDLE:
                self._start()
            elif self.state is State.RECORDING:
                self._finish(pressed_at=self.clock())
            else:
                self.notify("Still transcribing the last recording; wait a moment.")

    def _start(self) -> None:
        cfg = self.config()
        errors = validate(cfg)
        if errors:
            self.notify("STT is not set up yet: " + next(iter(errors.values())) + ". Open Settings.")
            return
        self._run += 1
        run = self._run
        session: SessionLike | None = None
        try:
            if cfg.realtime:
                if self.open_stream is None:
                    raise AppError("Real-time recognition is not available in this build.")
                session = self.open_stream(
                    cfg,
                    lambda text: self._live_text(run, text),
                    lambda message: self._live_failed(run, message),
                )
                session.start()
            self.recorder.start(
                on_stop=self._stopped_by_itself,
                on_audio=self._listening,
                on_block=session.feed if session is not None else None,
            )
        except AppError as exc:
            if session is not None:
                session.cancel()
            self._set(State.IDLE, str(exc))
            self.notify(str(exc))
            return
        self._cfg, self._session, self._live = cfg, session, session is not None
        self._set(State.RECORDING, STARTING)

    def _live_text(self, run: int, text: str) -> None:
        if run == self._run and self._live:
            self.on_text(text)

    def _live_failed(self, run: int, message: str) -> None:
        # On a separate thread: the session may report from inside recorder.stop()
        # (which holds the lock and waits for the audio feed).
        threading.Thread(
            target=self._abort_recording, args=(run, message), name="stt-live-failed", daemon=True
        ).start()

    def _abort_recording(self, run: int, message: str) -> None:
        with self._lock:
            # While transcribing, the session's finish() reports the same failure.
            if run != self._run or self.state is not State.RECORDING:
                return
            self.recorder.cancel()
            self._session, self._live = None, False
            self._set(State.IDLE, message)
            self.notify(message)

    def _listening(self) -> None:
        with self._lock:
            if self.state is State.RECORDING:
                self._set(State.RECORDING, LISTENING)

    def _stopped_by_itself(self, reason: str) -> None:
        with self._lock:
            if self.state is not State.RECORDING:
                return
            if reason == "limit":
                self.notify("Maximum recording length reached; transcribing now.")
            else:
                self.notify("The microphone stopped delivering audio; transcribing what was recorded.")
            self._finish(pressed_at=self.clock())

    def _finish(self, pressed_at: float) -> None:
        """Called with the lock held while recording."""
        session, self._session = self._session, None
        try:
            wav = self.recorder.stop()  # every block has reached the session when it returns
        except AppError as exc:
            if session is not None:
                session.cancel()
            self._live = False
            self._set(State.IDLE, str(exc))
            self.notify(str(exc))
            return
        self._set(State.TRANSCRIBING)
        self._worker = threading.Thread(
            target=self._deliver,
            args=(self._cfg, wav, pressed_at, session),
            name="stt-transcribe",
            daemon=True,
        )
        self._worker.start()

    def _deliver(
        self, cfg: Config, wav: bytes, pressed_at: float, session: SessionLike | None = None
    ) -> None:
        message = ""
        try:
            text = session.finish() if session is not None else self.transcribe(cfg, wav)
            self._live = False
            if not text:
                # Say who answered: an empty answer from a server is often the server's fault.
                message = (
                    "The local model recognized no speech."
                    if cfg.source == "local"
                    else "The server received the recording but returned no text."
                )
                self.notify(message)
                return
            with self._lock:
                self._set(State.TRANSCRIBING, DELIVERING)
            desktop = self.desktop()
            desktop.copy(text)
            wait = PASTE_MIN_DELAY - (self.clock() - pressed_at)
            if wait > 0:
                self.sleep(wait)
            # A held Ctrl+Alt would turn Ctrl+V into another shortcut (bounded wait).
            self.wait_released(RELEASE_TIMEOUT)
            try:
                desktop.paste(cfg.paste_keys)
            except AppError as exc:
                message = f"Copied to the clipboard, but paste failed: {exc}"
                self.notify(message)
                return
            message = f"Pasted {len(text)} characters."
        except AppError as exc:
            message = str(exc)
            self.notify(message)
        except Exception as exc:  # unexpected: report it, never leave the state stuck
            message = f"Unexpected error: {type(exc).__name__}: {exc}"
            self.notify(message)
        finally:
            self._live = False
            with self._lock:
                self._set(State.IDLE, message)

    def shutdown(self) -> None:
        with self._lock:
            if self.recorder.active:
                self.recorder.cancel()
            session, self._session, self._live = self._session, None, False
            if session is not None:
                session.cancel()
        if self._worker is not None:
            self._worker.join(5)
