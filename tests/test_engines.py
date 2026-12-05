"""Mode dispatch, the connection test and the background model download."""

import threading

import pytest

from stt import AppError
from stt.config import Config
from stt.engines import Engines, ModelDownload
from stt.models import Cancelled, Manifest

REMOTE = Config(base_url="https://stt.example.test/v1", model="m")


class FakeSession:
    def __init__(self, cfg, on_text, on_error, text="", error=None):
        self.cfg, self.text, self.error, self.fed = cfg, text, error, []

    def start(self):
        pass

    def feed(self, pcm):
        self.fed.append(pcm)

    def finish(self):
        if self.error:
            raise AppError(self.error)
        return self.text


class FakeLocal:
    def __init__(self):
        self.calls = []

    def transcribe(self, cfg, wav):
        self.calls.append(("transcribe", wav))
        return "local text"

    def open_stream(self, cfg, on_text, on_error):
        self.calls.append(("stream", cfg.language))
        return FakeSession(cfg, on_text, on_error, text="")

    def preload(self, realtime):
        self.calls.append(("preload", realtime))

    def unload(self):
        self.calls.append(("unload",))


class FakeModels:
    def __init__(self, installed=True):
        self._installed = installed
        self.manifest = Manifest(
            {
                "model_id": "m-r1",
                "display_name": "Test model",
                "archive_size": 1000,
                "files": {"a": {"size": 3000}},
            }
        )
        self.part_bytes = 0
        self.install_effect = None
        self.removed = False

    def installed(self):
        return self._installed

    def partial_bytes(self):
        return self.part_bytes

    def space_needed(self):
        return 1000 - self.part_bytes + 3000

    def remove(self):
        self.removed = True
        self._installed = False

    def install(self, progress, cancel):
        for done in (0, 250, 500, 1000):
            progress("download", done, 1000)
        if self.install_effect:
            raise self.install_effect
        self._installed = True


def engines(installed=True, realtime=None):
    local = FakeLocal()
    sessions = []

    def make_session(cfg, on_text, on_error):
        s = (realtime or FakeSession)(cfg, on_text, on_error)
        sessions.append(s)
        return s

    e = Engines(
        FakeModels(installed), remote=lambda cfg, wav: "remote text", local=local, realtime=make_session
    )
    return e, local, sessions


def test_dispatch_by_source_and_mode():
    e, local, sessions = engines()
    assert e.transcribe(REMOTE, b"WAV") == "remote text"
    assert e.transcribe(Config(source="local"), b"WAV") == "local text"
    e.open_stream(Config(source="local", realtime=True, language="cs"), print, print)
    assert local.calls == [("transcribe", b"WAV"), ("stream", "cs")]
    e.open_stream(Config(**{**REMOTE.__dict__, "realtime": True}), print, print)
    assert len(sessions) == 1


@pytest.mark.parametrize(
    "cfg,expected",
    [
        (REMOTE, "The server works (normal recognition)"),
        (Config(**{**REMOTE.__dict__, "realtime": True}), "The server works (real-time recognition)"),
        (Config(source="local"), "The local model works (normal recognition)"),
        (Config(source="local", realtime=True), "The local model works (real-time recognition)"),
    ],
)
def test_connection_test_runs_the_configured_mode(cfg, expected):
    e, _, sessions = engines()
    assert e.test(cfg, b"WAV").startswith(expected)
    if cfg.realtime and cfg.source == "remote":
        assert sessions[0].fed == [b"\x00\x00" * 16000]


def test_connection_test_reports_a_realtime_failure():
    e, _, _ = engines(realtime=lambda cfg, t, err: FakeSession(cfg, t, err, error="no real-time endpoint"))
    with pytest.raises(AppError, match="no real-time endpoint"):
        e.test(Config(**{**REMOTE.__dict__, "realtime": True}), b"WAV")


def wait_for(condition, timeout=5):
    done = threading.Event()
    for _ in range(int(timeout * 100)):
        if condition():
            return True
        done.wait(0.01)
    return False


def test_prepare_loads_the_local_mode_or_frees_it():
    e, local, _ = engines()
    e.prepare(Config(source="local", realtime=True))
    assert wait_for(lambda: ("preload", True) in local.calls)
    e.prepare(REMOTE)
    assert wait_for(lambda: ("unload",) in local.calls)
    e, local, _ = engines(installed=False)
    e.prepare(Config(source="local"))
    assert wait_for(lambda: local.calls == [("unload",)])


def download(models):
    seen = []
    d = ModelDownload(models, seen.append)
    return d, seen


def test_download_reports_progress_and_installed():
    models = FakeModels(installed=False)
    d, seen = download(models)
    assert d.status().state == "missing" and "Download 0.0 GB" in d.status().message
    d.start()
    assert d.wait(5)
    states = [s.state for s in seen]
    assert states[0] == "downloading" and states[-1] == "installed"
    assert [s.percent for s in seen if s.state == "downloading"][-1] == 100.0


def test_download_failure_and_cancel_states():
    models = FakeModels(installed=False)
    models.install_effect = AppError("The model download failed: the server answered HTTP 404.")
    d, seen = download(models)
    d.start()
    assert d.wait(5)
    assert seen[-1].state == "failed" and "HTTP 404" in seen[-1].message
    models.install_effect = Cancelled("cancelled")
    models.part_bytes = 400
    d.start()
    assert d.wait(5)
    assert seen[-1].state == "partial" and seen[-1].percent == 40.0  # failure cleared, resumable


def test_remove_refused_while_downloading():
    models = FakeModels(installed=True)
    gate = threading.Event()
    models.install = lambda progress, cancel: gate.wait(5)
    d, seen = download(models)
    d.start()
    with pytest.raises(AppError, match="Cancel the download first"):
        d.remove()
    gate.set()
    assert d.wait(5)
    d.remove()
    assert models.removed and seen[-1].state == "missing"


def test_status_messages_for_partial_and_failed():
    models = FakeModels(installed=False)
    models.manifest = Manifest({**models.manifest.data, "archive_size": 600_000_000})
    models.space_needed = lambda: 1_800_000_000
    models.part_bytes = 200_000_000
    d, _ = download(models)
    assert d.status().message == "0.2 GB of 0.6 GB downloaded; finishing needs 1.8 GB free disk space."
    d.error = "Cannot reach the model download server: timed out. Check the connection."
    assert d.status().state == "failed" and d.status().message.startswith("Cannot reach")
    assert "0.2 GB of 0.6 GB" in d.status().message
