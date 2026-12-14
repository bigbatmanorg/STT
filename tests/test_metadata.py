import sys
import tomllib
from pathlib import Path

import pytest

import stt
from stt import legacy

ROOT = Path(__file__).resolve().parent.parent


def test_package_version_matches_pyproject():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["version"] == stt.VERSION
    assert "neutralino" not in " ".join(project["dependencies"])


def test_installers_install_this_version():
    assert f"\nVERSION={stt.VERSION}\n" in (ROOT / "install.sh").read_text()
    assert f'\n$Version = "{stt.VERSION}"\n' in (ROOT / "install.ps1").read_text()


def xdg(tmp_path):
    return {
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
    }


@pytest.mark.skipif(sys.platform != "linux", reason="XDG folders; the earlier ID existed only on Linux")
def test_folders_of_the_earlier_id_are_moved(tmp_path):
    env = xdg(tmp_path)
    (tmp_path / "cfg/org.example.stt").mkdir(parents=True)
    (tmp_path / "cfg/org.example.stt/config.json").write_text("{}")
    (tmp_path / "data/org.example.stt/models/m").mkdir(parents=True)
    report = legacy.migrate_dirs(env)
    assert (tmp_path / f"cfg/{stt.APP_ID}/config.json").read_text() == "{}"
    assert (tmp_path / f"data/{stt.APP_ID}/models/m").is_dir()
    assert not (tmp_path / "cfg/org.example.stt").exists()
    assert len(report) == 2
    assert legacy.migrate_dirs(env) == []  # second start: nothing left to move


def test_existing_new_folder_is_never_overwritten(tmp_path):
    env = xdg(tmp_path)
    (tmp_path / "cfg/org.example.stt").mkdir(parents=True)
    (tmp_path / "cfg/org.example.stt/config.json").write_text("old")
    (tmp_path / f"cfg/{stt.APP_ID}").mkdir(parents=True)
    (tmp_path / f"cfg/{stt.APP_ID}/config.json").write_text("new")
    assert legacy.migrate_dirs(env) == []
    assert (tmp_path / f"cfg/{stt.APP_ID}/config.json").read_text() == "new"
    assert (tmp_path / "cfg/org.example.stt/config.json").read_text() == "old"
