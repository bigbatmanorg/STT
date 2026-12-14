"""Microphone list and the parec capture backend (a fake parec; no sound server needed)."""

import json
import os
import sys
import threading
import types

import pytest

from stt import AppError, mics
from stt.recorder import Recorder

# The fake `parec` is a script with a #! line; Windows never uses this backend.
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="Linux code path")
SOURCES = [
    {
        "name": "alsa_output.hdmi.monitor",
        "description": "Monitor of HDMI",
        "properties": {"device.class": "monitor"},
    },
    {"name": "alsa_input.usb", "description": "USB Mic", "properties": {"device.class": "sound"}},
    {"name": "bluez_input.AA:BB", "description": "Headset", "properties": {}},
]


def test_sources_leave_out_monitors():
    found = mics.parse_sources(json.dumps(SOURCES))
    assert found == [
        mics.Microphone("alsa_input.usb", "USB Mic"),
        mics.Microphone("bluez_input.AA:BB", "Headset"),
    ]
    assert mics.parse_sources("") == []


def test_list_names_the_desktop_default(monkeypatch):
    monkeypatch.setattr(mics, "sound_server", lambda: True)
    answers = {"get-default-source": "bluez_input.AA:BB\n", "list": json.dumps(SOURCES)}
    monkeypatch.setattr(mics, "_pactl", lambda *args: answers[args[-2] if "list" in args else args[0]])
    found = mics.list_microphones()
    assert found[0] == mics.Microphone("", "System default (Headset)")
    assert [m.id for m in found[1:]] == ["alsa_input.usb", "bluez_input.AA:BB"]


def test_a_chosen_microphone_that_is_gone_is_an_error_not_the_default(monkeypatch):
    monkeypatch.setattr(mics, "pulse_sources", lambda: [mics.Microphone("alsa_input.usb", "USB Mic")])
    assert mics.PulseBackend("").query_devices()["default_samplerate"] == 16000
    assert mics.PulseBackend("alsa_input.usb").query_devices()["name"] == "alsa_input.usb"
    with pytest.raises(AppError, match="not connected"):
        mics.PulseBackend("bluez_input.AA:BB").query_devices()
    monkeypatch.setattr(mics, "pulse_sources", lambda: [])
    with pytest.raises(AppError, match="No microphone"):
        mics.PulseBackend("").query_devices()


@pytest.fixture
def fake_parec(tmp_path, monkeypatch):
    """A `parec` that records its arguments and writes one second of samples in odd-sized pieces."""
    script = tmp_path / "parec"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import sys, time\n"
        f"open({str(tmp_path / 'args')!r}, 'w').write(' '.join(sys.argv[1:]))\n"
        "out = sys.stdout.buffer\n"
        "data = (1000).to_bytes(2, 'little') * 16000\n"
        "for i in range(0, len(data), 999):\n"
        "    out.write(data[i:i + 999]); out.flush(); time.sleep(0.002)\n"
        "time.sleep(30)\n"
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(mics, "pulse_sources", lambda: [mics.Microphone("alsa_input.usb", "USB Mic")])
    return tmp_path


@linux_only
def test_recorder_records_from_the_chosen_source_through_parec(fake_parec):
    rec = Recorder(sd=mics.PulseBackend("alsa_input.usb"))
    heard = threading.Event()
    rec.start(on_stop=lambda reason: None, on_audio=heard.set)
    assert heard.wait(5)
    threading.Event().wait(0.4)
    wav = rec.stop()
    args = (fake_parec / "args").read_text()
    assert "--device=alsa_input.usb" in args and "--rate=16000" in args and "--channels=1" in args
    assert (rec.rate, rec.channels) == (16000, 1)
    assert len(wav) > 44 + 16000 * 2 * 0.3 and (len(wav) - 44) % 2 == 0  # whole samples only
    assert max(rec.levels(4)) > 0
    assert not rec.active


@linux_only
def test_parec_ending_by_itself_reports_a_lost_device(tmp_path, monkeypatch):
    script = tmp_path / "parec"
    script.write_text("#!/bin/sh\nhead -c 3200 /dev/zero\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(mics, "pulse_sources", lambda: [mics.Microphone("m", "M")])
    rec, why = Recorder(sd=mics.PulseBackend("")), []
    ended = threading.Event()
    rec.start(on_stop=lambda reason: (why.append(reason), ended.set()))
    assert ended.wait(5) and why == ["device"]
    rec.cancel()


class FakeSd:
    CallbackStop = RuntimeError

    def __init__(self):
        self.opened = []

    def query_devices(self, device=None, kind=None):
        devices = [
            {"name": "HDMI", "max_input_channels": 0},
            {"name": "USB Mic", "max_input_channels": 2},
        ]
        return devices if device is None and kind is None else {"device": device, "kind": kind}

    def check_input_settings(self, **settings):
        self.opened.append(("check", settings["device"]))

    def RawInputStream(self, **settings):  # noqa: N802
        self.opened.append(("open", settings["device"]))


def test_portaudio_backend_opens_the_named_device(monkeypatch):
    monkeypatch.setattr(mics.sys, "platform", "linux")
    monkeypatch.setattr(mics, "_stream", None)
    sd = FakeSd()
    chosen = mics.PortAudioBackend(sd, "USB Mic")
    assert chosen.query_devices(kind="input") == {"device": 1, "kind": "input"}
    chosen.check_input_settings(channels=1)
    chosen.RawInputStream(channels=1)
    mics.PortAudioBackend(sd, "").RawInputStream(channels=1)
    assert sd.opened == [("check", 1), ("open", 1), ("open", None)]
    with pytest.raises(AppError, match="not connected"):
        mics.PortAudioBackend(sd, "HDMI").query_devices()  # an output is not a microphone


class WindowsSd:
    """One microphone as PortAudio lists it on Windows (shortened from a real list)."""

    CallbackStop = RuntimeError

    def __init__(self):
        self.restarts = 0
        self.devices = [
            ("Microsoft Sound Mapper - Input", 2),
            ("Microphone Array (2- Realtek(R)", 4),  # MME cuts names
            ("Primary Sound Capture Driver", 2),
            ("Microphone Array (2- Realtek(R) Audio)", 4),
            ("Speakers (2- Realtek(R) Audio)", 0),
            ("Microphone Array (2- Realtek(R) Audio)", 2),
            ("PC Speaker (Realtek HD Audio output with SST)", 2),
        ]

    def query_devices(self):
        return [{"name": name, "max_input_channels": inputs} for name, inputs in self.devices]

    def query_hostapis(self):
        return [
            {"name": "MME", "devices": [0, 1], "default_input_device": 1},
            {"name": "Windows DirectSound", "devices": [2, 3, 4], "default_input_device": 2},
            {"name": "Windows WASAPI", "devices": [5], "default_input_device": 5},
            {"name": "Windows WDM-KS", "devices": [6], "default_input_device": 6},
        ]

    def _terminate(self):
        self.restarts += 1

    def _initialize(self):
        pass

    def RawInputStream(self, **settings):  # noqa: N802
        return types.SimpleNamespace(closed=False, device=settings["device"])


@pytest.fixture
def windows_sd(monkeypatch):
    sd = WindowsSd()
    monkeypatch.setattr(mics.sys, "platform", "win32")
    monkeypatch.setattr(mics, "_sounddevice", lambda: sd)
    monkeypatch.setattr(mics, "_stream", None)
    return sd


def test_windows_lists_each_microphone_once(windows_sd):
    name = "Microphone Array (2- Realtek(R) Audio)"
    assert mics.list_microphones() == [mics.Microphone("", "System default"), mics.Microphone(name, name)]
    assert mics.backend(name).RawInputStream().device == 3
    with pytest.raises(AppError, match="not connected"):
        mics.PortAudioBackend(windows_sd, "PC Speaker (Realtek HD Audio output with SST)")._device()


def test_windows_reads_the_devices_again_but_never_during_a_recording(windows_sd):
    stream = mics.backend("").RawInputStream()
    assert windows_sd.restarts == 1 and stream.device is None
    mics.list_microphones()  # "Refresh" while recording
    assert windows_sd.restarts == 1
    stream.closed = True
    mics.list_microphones()
    assert windows_sd.restarts == 2
