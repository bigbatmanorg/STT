import os
import stat
import sys

import pytest

from stt import APP_ID, AppError, desktop, install, ipc

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="Linux code path")


@pytest.fixture(autouse=True)
def runtime(tmp_path, monkeypatch):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    return run


def test_instance_lock_is_exclusive():
    a, b = ipc.InstanceLock(), ipc.InstanceLock()
    assert a.acquire()
    assert not b.acquire()
    a.release()
    assert b.acquire()
    b.release()


@linux_only
def test_runtime_dir_is_private(runtime):
    path = ipc.runtime_dir()
    assert path == runtime / APP_ID
    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    path.chmod(0o755)
    with pytest.raises(AppError, match="not private"):
        ipc.runtime_dir()


def test_command_round_trip():
    seen = []
    server = ipc.CommandServer(lambda cmd: seen.append(cmd) or f"did {cmd}")
    server.start()
    try:
        assert ipc.send("toggle") == "did toggle"
        assert ipc.send("ping") == "did ping"
        assert seen == ["toggle", "ping"]
    finally:
        server.close()
    assert not os.path.exists(ipc.address()[0])


def test_unknown_command_refused_by_server():
    from multiprocessing.connection import Client

    server = ipc.CommandServer(lambda cmd: "ok")
    server.start()
    try:
        with Client(*ipc.address()) as conn:
            conn.send_bytes(b"rm -rf")
            assert conn.recv_bytes() == b"unknown command"
    finally:
        server.close()


def test_send_without_service():
    with pytest.raises(AppError, match="not running"):
        ipc.send("toggle")


@linux_only
def test_install_writes_entries_and_unit(tmp_path):
    env = {
        "HOME": str(tmp_path),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
    }
    argv = ["/opt/my env/bin/python", "-m", "stt"]
    report = install.install(enable=False, env=env, argv=argv, refresh=False)
    loc = install.locations(env)
    assert len(report) == 4
    assert loc["icon"].read_bytes().startswith(b"\x89PNG")
    entry = loc["entry"].read_text()
    toggle = loc["toggle"].read_text()
    unit = loc["unit"].read_text()
    assert 'Exec="/opt/my env/bin/python" -m stt\n' in entry
    assert f"Icon={loc['icon'].stem}\n" in entry
    assert 'Exec="/opt/my env/bin/python" -m stt toggle\n' in toggle
    assert "Name=STT: Start/stop dictation" in toggle
    assert 'ExecStart="/opt/my env/bin/python" -m stt\n' in unit
    assert "WantedBy=graphical-session.target" in unit
    assert loc["unit"].parent == tmp_path / "cfg/systemd/user"
    removed = install.uninstall(env=env, disable=False)
    assert len(removed) == 4
    assert not any(p.exists() for p in loc.values())


def test_exec_quoting_escapes_specials():
    assert install._exec(["/a b/py", "100%"]) == '"/a b/py" "100%%"'
    assert install._exec(['/x"y']) == '"/x\\\\"y"'


def test_session_type():
    if sys.platform == "win32":
        assert desktop.session_type({}) == "windows"
        assert isinstance(desktop.create(None), desktop.WindowsDesktop)
        return
    assert desktop.session_type({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}) == "wayland"
    assert desktop.session_type({"DISPLAY": ":0"}) == "x11"
    assert desktop.session_type({}) == "none"


def test_missing_helper_is_explained(monkeypatch):
    monkeypatch.setattr(desktop.shutil, "which", lambda name: None)
    with pytest.raises(AppError, match="'wl-copy' is not installed"):
        desktop.run_helper(["wl-copy"], b"x")


@linux_only
def test_failing_helper_reports_exit_and_stderr():
    with pytest.raises(AppError, match=r"'sh' failed \(exit 3\): bad"):
        desktop.run_helper(["sh", "-c", "echo bad >&2; exit 3"])


def test_x11_uses_xdotool_keysyms(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop, "run_helper", lambda argv, data=None: calls.append((argv, data)))
    monkeypatch.setattr(desktop.shutil, "which", lambda name: "/usr/bin/" + name if name == "xsel" else None)
    d = desktop.X11Desktop()
    d.copy("héllo")
    d.paste("shift+insert")
    assert calls == [
        (["xsel", "--clipboard", "--input"], "héllo".encode()),
        (["xdotool", "key", "--clearmodifiers", "shift+Insert"], None),
    ]


@linux_only
def test_helper_that_forks_a_background_owner_returns_at_once():
    # wl-copy and xclip fork a child that keeps the selection; it inherits the
    # helper's stdio. Waiting for EOF on a pipe would hang until the timeout.
    import time

    start = time.monotonic()
    desktop.run_helper(["sh", "-c", "sleep 3 & exit 0"])
    assert time.monotonic() - start < 1.5


@linux_only
def test_install_removes_entries_of_the_earlier_app_id(tmp_path):
    env = {
        "HOME": str(tmp_path),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
    }
    apps = tmp_path / "data/applications"
    apps.mkdir(parents=True)
    old = [apps / "org.example.stt.desktop", apps / "org.example.stt.toggle.desktop"]
    for p in old:
        p.write_text("[Desktop Entry]\n")
    report = install.install(enable=False, env=env, argv=["/py", "-m", "stt"], refresh=False)
    assert not any(p.exists() for p in old)
    assert sum("earlier app ID" in line for line in report) == 2
    assert install.locations(env)["entry"].exists()


@linux_only
def test_launcher_is_the_bundle_script_when_set(tmp_path, monkeypatch):
    script = tmp_path / "stt"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setenv("STT_LAUNCHER", str(script))
    assert install.launcher() == [str(script)]
    monkeypatch.setenv("STT_LAUNCHER", "relative/stt")
    assert install.launcher()[1:] == ["-m", "stt"]
