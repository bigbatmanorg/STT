import gc
import secrets
import subprocess

import pytest


@pytest.fixture(autouse=True)
def private_command_channel(tmp_path, monkeypatch):
    """Never reach a real running STT: on Windows the named pipe and the lock folder
    are named after USERNAME, on Linux they live in XDG_RUNTIME_DIR."""
    monkeypatch.setenv("USERNAME", "stt-test-" + secrets.token_hex(6))
    run = tmp_path / "xdg-run"
    run.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))


BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:dir={dir}</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


@pytest.fixture
def bus_address(monkeypatch, tmp_path):
    config = tmp_path / "bus.conf"
    config.write_text(BUS_CONFIG.format(dir=tmp_path))
    proc = subprocess.Popen(
        ["dbus-daemon", f"--config-file={config}", "--nofork", "--print-address"],
        stdout=subprocess.PIPE,
        text=True,
    )
    address = proc.stdout.readline().strip()
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
    yield address
    proc.terminate()
    proc.wait(5)


@pytest.fixture
def tk_root():
    """A Tk root that is never shown (windows stay withdrawn: nothing appears on the
    desktop). Skips without an X display."""
    import tkinter as tk

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display for Tk: {exc}")
    root.withdraw()
    yield root
    gc.collect()  # Tk variables must be freed on this thread, while the root exists
    root.destroy()
