"""Service helpers that need no window runtime."""

from stt.app import exit_status, mode_label


def test_requested_stop_is_a_clean_exit():
    # The window runtime is stopped with SIGTERM and reports 143; systemd's
    # Restart=on-failure would start the service again after Quit.
    assert exit_status(143, stop_requested=True) == 0
    assert exit_status(None, stop_requested=True) == 0


def test_unrequested_end_keeps_the_runtime_code():
    assert exit_status(143, stop_requested=False) == 143
    assert exit_status(1, stop_requested=False) == 1
    assert exit_status(None, stop_requested=False) == 0


# ---------------------------------------------------------------- settings page

import pytest  # noqa: E402
from neutralino import ui  # noqa: E402

from stt.app import Service  # noqa: E402
from stt.config import Config, ConfigStore, save  # noqa: E402
from stt.controller import State  # noqa: E402
from stt.engines import DownloadStatus, ModelDownload  # noqa: E402
from stt.models import ModelManager  # noqa: E402


class StubController:
    state = State.IDLE


@pytest.mark.parametrize(
    "cfg",
    [Config(base_url="https://stt.example.test/v1"), Config(source="local", realtime=True, language="cs")],
)
@pytest.mark.parametrize("state", ["missing", "downloading", "partial", "failed", "installed"])
def test_settings_page_builds_in_every_model_state(tmp_path, cfg, state):
    """Builds the real component tree (outside a window): catches wrong props and bindings."""
    save(tmp_path / "config.json", cfg)
    s = Service.__new__(Service)
    s.store = ConfigStore(tmp_path / "config.json")
    s.status = ui.State("Ready")
    s.shortcut_text = ui.State("Shortcut: Ctrl+Alt+D")
    s.shortcut = None
    s.controller = StubController()
    s.models = ModelManager(tmp_path / "models")
    s.model_status = ui.State(DownloadStatus(state, 40.0, f"model {state}"))
    s.download = ModelDownload(s.models, s.model_status.set)
    s.build_page()
    s.model_status.set(DownloadStatus("installed", 100.0, "done"))  # bindings re-run with new values


def test_mode_label_names_the_saved_mode():
    assert mode_label(Config()) == "Remote server"
    assert mode_label(Config(realtime=True)) == "Remote server · real-time"
    assert mode_label(Config(source="local")) == "Local model"
    assert mode_label(Config(source="local", realtime=True)) == "Local model · real-time"
