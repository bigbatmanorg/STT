"""Remote real-time client against a local websockets server that replays a real session's shape."""

import base64
import json
import threading
from pathlib import Path

import pytest
from websockets.sync.server import serve

from stt import AppError
from stt import realtime as rt
from stt.config import Config
from stt.realtime import RemoteRealtime, realtime_url

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "realtime_transcription_session.json").read_text())
SECOND = b"\x01\x00" * 16000  # 1 s of PCM16 16 kHz mono


class FakeServer:
    """Behaves like the gateway: session.created, deltas while audio arrives, completed on the final commit.

    mode: "ok", "error" (error event after audio), "silent" (never completes),
          "realtime" (non-transcription session, vLLM event names), "reject" (HTTP 401), "garbage".
    """

    def __init__(self, mode="ok"):
        self.mode = mode
        self.received: list[dict] = []
        self.path = ""
        self.auth = None
        self.audio = b""

        def process_request(connection, request):
            self.path, self.auth = request.path, request.headers.get("Authorization")
            if mode == "reject":
                return connection.respond(401, "Unauthorized\n")
            return None

        self.server = serve(self.handle, "127.0.0.1", 0, process_request=process_request)
        self.url = f"http://127.0.0.1:{self.server.socket.getsockname()[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def handle(self, ws):
        if self.mode == "garbage":
            ws.send("not json")
            return
        created = json.loads(json.dumps(FIXTURE["session_created"]))
        if self.mode == "realtime":
            created["session"] = {"id": "sess_test", "object": "realtime.session"}
        ws.send(json.dumps(created))
        deltas = list(FIXTURE["deltas"])
        for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            kind = msg["type"]
            if kind == "session.update":
                ws.send(json.dumps({"type": FIXTURE["session_updated_type"], "session": {}, "event_id": "e"}))
            elif kind == "input_audio_buffer.append":
                self.audio += base64.b64decode(msg["audio"])
                if self.mode == "error":
                    ws.send(json.dumps({"type": "error", "error": {"message": "model overloaded"}}))
                elif self.mode != "silent" and deltas:
                    ws.send(json.dumps(self._delta(deltas.pop(0))))
            elif kind == "input_audio_buffer.commit" and msg.get("final"):
                if self.mode == "silent":
                    continue
                for d in deltas:
                    ws.send(json.dumps(self._delta(d)))
                done = dict(FIXTURE["completed"])
                if self.mode == "realtime":
                    done = {"type": "transcription.done", "text": done["transcript"]}
                ws.send(json.dumps(done))

    def _delta(self, d):
        if self.mode == "realtime":
            return {"type": "transcription.delta", "delta": d["delta"]}
        return d

    def close(self):
        self.server.shutdown()


@pytest.fixture
def server():
    servers = []

    def start(mode="ok"):
        s = FakeServer(mode)
        servers.append(s)
        return s

    yield start
    for s in servers:
        s.close()


def session(url, key="sk-test", model="asr-realtime"):
    texts, errors = [], []
    s = RemoteRealtime(
        Config(base_url=url, api_key=key, model=model, realtime=True), texts.append, errors.append
    )
    return s, texts, errors


def test_url_from_base_url():
    assert realtime_url("https://h.example.test/v1", "m") == "wss://h.example.test/v1/realtime?model=m"
    assert (
        realtime_url("http://h.example.test:4000/v1/", "m") == "ws://h.example.test:4000/v1/realtime?model=m"
    )
    assert realtime_url("https://h.example.test/v1/audio/transcriptions", "m") == (
        "wss://h.example.test/v1/realtime?model=m"
    )


def test_streams_audio_and_returns_the_final_text(server):
    srv = server()
    s, texts, errors = session(srv.url)
    s.start()
    for _ in range(3):
        for i in range(0, len(SECOND), 640):  # 20 ms blocks as the recorder delivers them
            s.feed(SECOND[i : i + 640])
    assert s.finish(timeout=10) == "Testing one, two, three."
    assert errors == []
    assert srv.path == "/v1/realtime?model=asr-realtime" and srv.auth == "Bearer sk-test"
    kinds = [m["type"] for m in srv.received]
    assert kinds[0] == "session.update" and srv.received[0]["model"] == "asr-realtime"
    assert "input_audio_buffer.commit" not in kinds[:-1]  # transcription session: no initial commit
    assert srv.received[-1] == {"type": "input_audio_buffer.commit", "final": True}
    assert srv.audio == SECOND * 3  # every byte, in order
    appends = [m for m in srv.received if m["type"] == "input_audio_buffer.append"]
    assert all(len(base64.b64decode(m["audio"])) >= rt.SEND_BYTES for m in appends[:-1])  # batched
    assert texts[0] == "Testing" and texts[-1] == "Testing one, two, three."
    assert texts == sorted(texts, key=len)  # live text only grows


def test_vllm_event_names_and_initial_commit(server):
    srv = server("realtime")
    s, texts, _ = session(srv.url, key="")
    s.start()
    s.feed(SECOND)
    assert s.finish(timeout=10) == "Testing one, two, three."
    assert srv.auth is None  # no key: no header
    assert [m["type"] for m in srv.received[:2]] == ["session.update", "input_audio_buffer.commit"]
    assert texts[-1] == "Testing one, two, three."


def test_server_error_is_reported_and_nothing_returned(server):
    srv = server("error")
    s, _, errors = session(srv.url)
    s.start()
    s.feed(SECOND)
    with pytest.raises(AppError, match="reported an error: model overloaded"):
        s.finish(timeout=10)
    assert errors == ["The real-time server reported an error: model overloaded"]


def test_rejected_key(server):
    srv = server("reject")
    s, _, errors = session(srv.url)
    s.start()
    s.feed(SECOND)
    with pytest.raises(AppError, match=r"rejected the API key \(HTTP 401\)"):
        s.finish(timeout=10)
    assert len(errors) == 1


def test_not_json(server):
    s, _, _ = session(server("garbage").url)
    s.start()
    with pytest.raises(AppError, match="not JSON"):
        s.finish(timeout=10)


def test_unreachable_server():
    s, _, errors = session("http://127.0.0.1:9/v1")
    s.start()
    with pytest.raises(AppError, match="Cannot connect to the real-time server"):
        s.finish(timeout=10)
    assert len(errors) == 1


def test_no_final_text_in_time(server, monkeypatch):
    monkeypatch.setattr(rt, "FINAL_TIMEOUT", 0.5)
    s, _, errors = session(server("silent").url)
    s.start()
    s.feed(SECOND)
    with pytest.raises(AppError, match="did not send the final text in time"):
        s.finish(timeout=10)
    assert len(errors) == 1


def test_backlog_over_the_limit_is_an_error_not_a_silent_drop(monkeypatch):
    monkeypatch.setattr(rt, "MAX_PENDING", len(SECOND))
    gate = threading.Event()

    def stuck_connect(url, headers):
        gate.wait(10)  # the connection never opens while audio arrives
        raise OSError("closed")

    texts, errors = [], []
    s = RemoteRealtime(
        Config(base_url="http://x.example.test/v1", model="m"), texts.append, errors.append, stuck_connect
    )
    s.start()
    s.feed(SECOND)
    s.feed(SECOND)
    assert errors == ["The real-time server is not keeping up with the audio."]
    gate.set()
    with pytest.raises(AppError, match="not keeping up"):
        s.finish(timeout=10)


def test_cancel_ends_the_session(server):
    srv = server("silent")
    s, _, errors = session(srv.url)
    s.start()
    s.feed(SECOND)
    s.cancel()
    s._thread.join(10)
    assert not s._thread.is_alive()
    assert errors == []  # a cancel is not reported as a failure
    with pytest.raises(AppError, match="cancelled"):
        s.finish(timeout=1)
