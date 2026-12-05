import json
import os
import stat

from stt.config import Config, ConfigStore, clean, load, save, validate


def valid() -> Config:
    return Config(base_url="https://stt.example.test/v1", model="whisper-1")


def test_defaults_are_not_valid_until_url_set():
    assert "base_url" in validate(Config())
    assert validate(valid()) == {}


def test_validate_rejects_bad_fields():
    bad = Config(base_url="ftp://x", model=" ", language="english", paste_keys="ctrl+x")
    assert set(validate(bad)) == {"base_url", "model", "language", "paste_keys"}


def test_clean_strips_and_lowercases():
    c = clean(Config(base_url=" https://h/v1 ", api_key=" k ", model=" m ", language=" EN "))
    assert (c.base_url, c.api_key, c.model, c.language) == ("https://h/v1", "k", "m", "en")


def test_save_load_round_trip_private_file(tmp_path):
    path = tmp_path / "cfg" / "config.json"
    cfg = Config(base_url="https://h/v1", api_key="secret", language="sk")
    save(path, cfg)
    if os.name == "posix":  # Windows: the user's profile folder ACL keeps it private
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load(path) == (cfg, "")
    assert json.loads(path.read_text())["schema"] == 2


def test_missing_file_gives_defaults(tmp_path):
    assert load(tmp_path / "none.json") == (Config(), "")


def test_corrupt_file_is_kept_aside(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not json")
    cfg, warning = load(path)
    assert cfg == Config()
    assert "moved" in warning
    assert not path.exists()
    assert len(list(tmp_path.glob("config.json.corrupt-*"))) == 1


def test_unknown_schema_and_wrong_types_are_invalid(tmp_path):
    for content in ({"schema": 99}, {"schema": 1, "model": 5}):
        path = tmp_path / "config.json"
        path.write_text(json.dumps(content))
        assert load(path)[0] == Config()
        assert load(path)[1] == ""  # second load: file was moved, defaults, no warning


def test_store_set_persists(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    store.set(valid())
    assert ConfigStore(tmp_path / "config.json").get() == valid()


def test_schema_1_is_migrated(tmp_path):
    path = tmp_path / "config.json"
    old = {
        "schema": 1,
        "base_url": "https://h/v1",
        "api_key": "k",
        "model": "m",
        "language": "en",
        "paste_keys": "ctrl+v",
    }
    path.write_text(json.dumps(old))
    cfg, warning = load(path)
    assert warning == ""
    assert cfg == Config(
        base_url="https://h/v1", api_key="k", model="m", language="en", source="remote", realtime=False
    )


def test_source_and_realtime_round_trip(tmp_path):
    path = tmp_path / "config.json"
    cfg = Config(source="local", realtime=True, language="cs")
    save(path, cfg)
    assert load(path) == (cfg, "")


def test_local_source_needs_no_server_settings():
    assert validate(Config(source="local")) == {}
    assert validate(Config(source="local", realtime=True, base_url="", model="")) == {}
    assert set(validate(Config(source="cloud"))) == {"source"}


def test_wrong_types_of_new_fields_are_invalid(tmp_path):
    for content in ({"schema": 2, "realtime": "yes"}, {"schema": 2, "source": 1}):
        path = tmp_path / "config.json"
        path.write_text(json.dumps(content))
        assert load(path)[0] == Config()
