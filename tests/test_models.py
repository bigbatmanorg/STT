"""Model download, verification and install with a small fake package on a local server."""

import hashlib
import http.server
import io
import tarfile
import threading

import pytest
import zstandard

from stt import AppError
from stt.models import STAMP, Cancelled, Manifest, ModelManager

TOP = "fake-model-r1"
FILES = {
    "offline/encoder.int8.onnx": b"offline-encoder" * 5000,
    "streaming/encoder.int8.onnx": b"streaming-encoder" * 5000,
    "decoder.onnx": b"decoder",
    "joiner.onnx": b"joiner",
    "tokens.txt": b"a 0\nb 1\n",
    "model.json": b"{}",
}


def make_tar(entries):
    """entries: list of (name, bytes or None for a directory, kind)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return zstandard.ZstdCompressor(level=3).compress(buf.getvalue())


def good_entries():
    entries = [(TOP, None, "dir"), (f"{TOP}/offline", None, "dir"), (f"{TOP}/streaming", None, "dir")]
    return entries + [(f"{TOP}/{n}", d, "file") for n, d in FILES.items()]


def manifest_for(archive, files=FILES, url="http://127.0.0.1:1/x"):
    return Manifest(
        {
            "model_id": TOP,
            "url": url,
            "archive_size": len(archive),
            "archive_sha256": hashlib.sha256(archive).hexdigest(),
            "top_dir": TOP,
            "offline_encoder": "offline/encoder.int8.onnx",
            "streaming_encoder": "streaming/encoder.int8.onnx",
            "decoder": "decoder.onnx",
            "joiner": "joiner.onnx",
            "tokens": "tokens.txt",
            "languages": {"auto": "Automatic", "en": "English"},
            "files": {n: {"size": len(d), "sha256": hashlib.sha256(d).hexdigest()} for n, d in files.items()},
        }
    )


class Server:
    """Serves one body; honours 'Range: bytes=N-' unless ranges=False; records requests."""

    def __init__(self, body, ranges=True, status=200):
        self.body, self.ranges, self.status, self.requests = body, ranges, status, []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                rng = self.headers.get("Range")
                outer.requests.append(rng)
                if outer.status != 200:
                    self.send_response(outer.status)
                    self.end_headers()
                    return
                body, code = outer.body, 200
                if rng and outer.ranges:
                    start = int(rng.split("=")[1].rstrip("-"))
                    body, code = outer.body[start:], 206
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/model.tar.zst"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def serve():
    servers = []

    def start(body, **kw):
        s = Server(body, **kw)
        servers.append(s)
        return s

    yield start
    for s in servers:
        s.close()


def manager(tmp_path, archive, url, files=FILES):
    return ModelManager(tmp_path / "models", manifest_for(archive, files, url))


def run(m, cancel=None):
    phases = []
    m.install(lambda phase, done, total: phases.append((phase, done, total)), cancel or threading.Event())
    return phases


def test_bundled_manifest_pins_the_release():
    m = Manifest.bundled()
    assert m.data["url"].startswith(
        "https://github.com/bigbatmanorg/stt-models/releases/download/model-nemotron-r1/"
    )
    assert m.archive_size == 641663726 and len(m.data["archive_sha256"]) == 64
    assert len(m.files) == 8 and "model.json" in m.files
    assert m.installed_size == 1402278760


def test_install_verifies_and_places_every_file(tmp_path, serve):
    archive = make_tar(good_entries())
    s = serve(archive)
    m = manager(tmp_path, archive, s.url)
    assert not m.installed()
    phases = run(m)
    assert m.installed()
    for name, data in FILES.items():
        assert (m.target / name).read_bytes() == data
    assert (m.target / STAMP).is_file()
    assert not m.part.exists() and not m.staging.exists()
    assert {p for p, _, _ in phases} == {"download", "verify", "install"}
    assert phases[-1][1] == phases[-1][2]  # finished at 100 %
    assert m.paths().streaming_encoder == m.target / "streaming/encoder.int8.onnx"


def test_interrupted_download_resumes_with_range(tmp_path, serve):
    archive = make_tar(good_entries())
    s = serve(archive)
    m = manager(tmp_path, archive, s.url)
    m.root.mkdir()
    m.part.write_bytes(archive[: len(archive) // 2])
    run(m)
    assert m.installed()
    assert s.requests == [f"bytes={len(archive) // 2}-"]


def test_server_ignoring_range_restarts_from_zero(tmp_path, serve):
    archive = make_tar(good_entries())
    s = serve(archive, ranges=False)
    m = manager(tmp_path, archive, s.url)
    m.root.mkdir()
    m.part.write_bytes(archive[: len(archive) // 2])
    run(m)
    assert m.installed()


def test_cancel_keeps_the_part_for_resume(tmp_path, serve):
    archive = make_tar(good_entries())
    s = serve(archive)
    m = manager(tmp_path, archive, s.url)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled, match="resumes next time"):
        run(m, cancel)
    assert not m.installed() and m.part.exists()


def test_damaged_archive_is_deleted(tmp_path, serve):
    archive = make_tar(good_entries())
    bad = archive[:-1] + bytes([archive[-1] ^ 1])
    s = serve(bad)
    m = ModelManager(tmp_path / "models", manifest_for(archive, FILES, s.url))  # pinned hash of the good one
    with pytest.raises(AppError, match="checksum mismatch"):
        run(m)
    assert not m.part.exists() and not m.installed()


@pytest.mark.parametrize(
    "entries,message",
    [
        (good_entries() + [(f"{TOP}/extra.bin", b"x", "file")], "unexpected entry"),
        (good_entries() + [(f"{TOP}/evil", None, "link")], "unexpected entry"),
        ([(f"{TOP}/../escape", b"x", "file")] + good_entries(), "unexpected entry"),
        ([e for e in good_entries() if not e[0].endswith("joiner.onnx")], "missing: joiner.onnx"),
        (
            [(n, (b"tampered" if n.endswith("decoder.onnx") else d), k) for n, d, k in good_entries()],
            "wrong size",
        ),
    ],
)
def test_bad_packages_are_refused_and_leave_nothing(tmp_path, serve, entries, message):
    archive = make_tar(entries)  # pinned to this archive: only the content checks can refuse it
    s = serve(archive)
    m = manager(tmp_path, archive, s.url)
    with pytest.raises(AppError, match=message):
        run(m)
    assert not m.installed() and not m.target.exists() and not m.staging.exists()


def test_same_size_wrong_content_is_refused(tmp_path, serve):
    files = dict(FILES, **{"joiner.onnx": b"JOINER"})  # same length, other bytes
    archive = make_tar([(f"{TOP}/{n}", d, "file") for n, d in files.items()])
    s = serve(archive)
    m = manager(tmp_path, archive, s.url, files=FILES)
    with pytest.raises(AppError, match="joiner.onnx is damaged"):
        run(m)
    assert not m.target.exists()


def test_http_error_and_unreachable_server(tmp_path, serve):
    archive = make_tar(good_entries())
    s = serve(archive, status=404)
    with pytest.raises(AppError, match="HTTP 404"):
        run(manager(tmp_path, archive, s.url))
    with pytest.raises(AppError, match="Cannot reach the model download server"):
        run(manager(tmp_path / "b", archive, "http://127.0.0.1:9/none"))


def test_not_enough_disk_space(tmp_path, monkeypatch, serve):
    archive = make_tar(good_entries())
    m = manager(tmp_path, archive, serve(archive).url)
    monkeypatch.setattr("shutil.disk_usage", lambda p: type("U", (), {"free": 10})())
    with pytest.raises(AppError, match="Not enough free disk space"):
        run(m)


def test_remove_and_incomplete_install_is_not_installed(tmp_path, serve):
    archive = make_tar(good_entries())
    m = manager(tmp_path, archive, serve(archive).url)
    run(m)
    (m.target / "decoder.onnx").write_bytes(b"short")
    assert not m.installed()
    with pytest.raises(AppError, match="not installed"):
        m.paths()
    m.remove()
    assert not m.target.exists()


def test_second_install_at_the_same_time_is_refused(tmp_path, serve):
    archive = make_tar(good_entries())
    m = manager(tmp_path, archive, serve(archive).url)
    m._lock.acquire()
    try:
        with pytest.raises(AppError, match="already being downloaded"):
            run(m)
    finally:
        m._lock.release()
