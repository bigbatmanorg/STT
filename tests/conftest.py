import secrets

import pytest


@pytest.fixture(autouse=True)
def private_command_channel(tmp_path, monkeypatch):
    """Never reach a real running STT: on Windows the named pipe and the lock folder
    are named after USERNAME, on Linux they live in XDG_RUNTIME_DIR."""
    monkeypatch.setenv("USERNAME", "stt-test-" + secrets.token_hex(6))
    run = tmp_path / "xdg-run"
    run.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
