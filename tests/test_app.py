"""Service helpers and the settings window with a stub service (windows never shown)."""

import sys
import threading
from pathlib import PurePosixPath

import pytest

from stt import theme
from stt.app import models_dir
from stt.config import Config, ConfigStore, save
from stt.engines import DownloadStatus, ModelDownload
from stt.mics import Microphone
from stt.models import ModelManager
from stt.paths import AppPaths
from stt.settings import SettingsWindow, mode_label


def test_mode_label_names_the_saved_mode():
    assert mode_label(Config()) == "Remote server"
    assert mode_label(Config(realtime=True)) == "Remote server · real-time"
    assert mode_label(Config(source="local")) == "Local model"
    assert mode_label(Config(source="local", realtime=True)) == "Local model · real-time"


def test_paths_are_where_earlier_releases_kept_them():
    env = {"HOME": "/home/u", "XDG_CONFIG_HOME": "/cfg", "XDG_DATA_HOME": "relative"}
    paths = AppPaths("app.id", env=env, platform="linux")

    def where(kind):
        return PurePosixPath(paths.location(kind).as_posix())

    assert where("config") == PurePosixPath("/cfg/app.id")
    assert where("data") == PurePosixPath("/home/u/.local/share/app.id")  # relative XDG value ignored
    assert where("log") == PurePosixPath("/home/u/.local/state/app.id/log")
    win = AppPaths("app.id", env={"APPDATA": r"C:\R", "LOCALAPPDATA": r"C:\L"}, platform="win32")
    assert str(win.location("config")).replace("\\", "/").endswith("R/app.id/config")
    assert str(win.location("cache")).replace("\\", "/").endswith("L/app.id/cache")


def test_folders_are_created_and_the_model_folder_is_per_platform(tmp_path):
    names = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA")
    paths = AppPaths("app.id", env={name: str(tmp_path / name) for name in names})
    assert paths.config_dir.is_dir() and tmp_path in paths.config_dir.parents
    want = "LOCALAPPDATA/app.id/models" if sys.platform == "win32" else "XDG_DATA_HOME/app.id/models"
    assert models_dir(paths) == tmp_path / want


class StubService:
    shortcut = None
    shortcut_text = "Current shortcut: Meta+L"

    def __init__(self, tmp_path, root, cfg, state):
        save(tmp_path / "config.json", cfg)
        self.store = ConfigStore(tmp_path / "config.json")
        self.models = ModelManager(tmp_path / "models")
        self.model_status = DownloadStatus(state, 40.0, f"model {state}")
        self.download = ModelDownload(self.models, lambda status: None)
        self.status = "Ready"
        self.fonts = theme.apply(root, theme.DARK, 1.0)
        self.changed = []
        self.root = root

    def ui(self, fn):
        self.root.after(0, fn)

    def settings_changed(self, cfg):
        self.changed.append(cfg)

    def stop(self):
        pass

    def remove_model(self):
        pass


@pytest.mark.parametrize(
    "cfg",
    [Config(base_url="https://stt.example.test/v1"), Config(source="local", realtime=True, language="cs")],
)
@pytest.mark.parametrize("state", ["missing", "downloading", "partial", "failed", "installed"])
def test_settings_window_builds_in_every_model_state(tk_root, tmp_path, cfg, state):
    service = StubService(tmp_path, tk_root, cfg, state)
    window = SettingsWindow(service, tk_root, theme.DARK, 1.5)
    window.set_model(DownloadStatus("installed", 100.0, "done"))
    window.set_status("Not set up: fill in the settings")
    assert window.read() == cfg  # the form round-trips the saved settings


def test_save_validates_then_stores_and_keeps_the_chosen_microphone(tk_root, tmp_path):
    service = StubService(
        tmp_path, tk_root, Config(base_url="https://a.test/v1", microphone="usb-mic"), "missing"
    )
    window = SettingsWindow(service, tk_root, theme.LIGHT, 1.0)
    window._set_mics([Microphone("", "System default (Built-in)"), Microphone("built-in", "Built-in")], "")
    assert window.vars["microphone"].get() == "usb-mic (not connected)"  # the saved one is kept
    window.vars["base_url"].set("not a url")
    window.save()
    assert service.changed == [] and "Not saved" in window.result.cget("text")
    assert window.errors["base_url"][0].winfo_manager() == "pack"

    window.vars["base_url"].set(" https://b.test/v1 ")
    window.vars["microphone"].set("Built-in")
    window.vars["realtime"].set(True)
    window.vars["paste_keys"].set("Shift+Insert")
    window.save()
    want = Config(
        base_url="https://b.test/v1", microphone="built-in", realtime=True, paste_keys="shift+insert"
    )
    assert service.changed == [want] and service.store.get() == want
    assert window.errors["base_url"][0].winfo_manager() == ""
    window._set_mics([Microphone("", "System default")], "")  # a refresh keeps the pick
    assert window._mic_id() == "built-in"


def test_test_button_reports_the_engine_result(tk_root, tmp_path):
    service = StubService(tmp_path, tk_root, Config(base_url="https://a.test/v1"), "missing")
    done = threading.Event()

    class Engines:
        def test(self, cfg, wav):
            done.set()
            return "The server works"

    service.engines = Engines()
    service.ui = lambda fn: (fn(), tk_root.quit())  # run the result on this thread's loop
    window = SettingsWindow(service, tk_root, theme.LIGHT, 1.0)
    calls = []
    service.ui = calls.append
    window.test()
    assert done.wait(5)
    for _ in range(100):
        if calls:
            break
        threading.Event().wait(0.02)
    calls[0]()
    assert window.result.cget("text") == "The server works"
    assert "disabled" not in window.test_button.state()
