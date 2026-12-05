"""The client against a real local HTTP server (port 0)."""

import threading
import time
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from stt import AppError
from stt.config import Config
from stt.transcribe import endpoint, transcribe

WAV = b"RIFF....WAVEfake-audio\x00\x01"


class Server:
    def __init__(self, status=200, body=b'{"text": " hello world "}', delay=0.0):
        self.status, self.body, self.delay = status, body, delay
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                raw = self.rfile.read(length)
                msg = BytesParser(policy=HTTP).parsebytes(
                    f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode() + raw
                )
                parts = {p.get_param("name", header="content-disposition"): p for p in msg.iter_parts()}
                outer.requests.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "fields": {k: p.get_content() for k, p in parts.items() if k != "file"},
                        "file": parts["file"].get_payload(decode=True),
                        "filename": parts["file"].get_filename(),
                    }
                )
                time.sleep(outer.delay)
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    servers = []

    def make(**kw):
        s = Server(**kw)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.close()


def test_endpoint():
    assert endpoint("https://h/v1") == "https://h/v1/audio/transcriptions"
    assert endpoint("https://h/v1/") == "https://h/v1/audio/transcriptions"
    assert endpoint("https://h/v1/audio/transcriptions") == "https://h/v1/audio/transcriptions"


def test_sends_multipart_and_returns_text(server):
    s = server()
    cfg = Config(base_url=s.url, api_key="k-test", model="large-v3", language="sk")
    assert transcribe(cfg, WAV) == "hello world"
    req = s.requests[0]
    assert req["path"] == "/v1/audio/transcriptions"
    assert req["auth"] == "Bearer k-test"
    assert req["fields"] == {"model": "large-v3", "language": "sk", "response_format": "json"}
    assert req["file"] == WAV
    assert req["filename"] == "audio.wav"


def test_no_key_and_no_language_are_omitted(server):
    s = server()
    transcribe(Config(base_url=s.url), WAV)
    req = s.requests[0]
    assert req["auth"] is None
    assert "language" not in req["fields"]


def test_http_error_shows_server_message_and_hint(server):
    s = server(status=401, body=b'{"error": {"message": "Invalid API key"}}')
    with pytest.raises(AppError, match="answered 401: Invalid API key.*API key"):
        transcribe(Config(base_url=s.url), WAV)


def test_answer_without_text_is_an_error(server):
    s = server(body=b"<html>proxy</html>")
    with pytest.raises(AppError, match="without a 'text' field"):
        transcribe(Config(base_url=s.url), WAV)


def test_unreachable_server():
    with pytest.raises(AppError, match="Cannot reach 127.0.0.1:9"):
        transcribe(Config(base_url="http://127.0.0.1:9/v1"), WAV, timeout=3)


def test_timeout(server):
    s = server(delay=1.5)
    with pytest.raises(AppError, match="did not answer within"):
        transcribe(Config(base_url=s.url), WAV, timeout=0.3)
