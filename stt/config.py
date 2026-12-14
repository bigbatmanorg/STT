"""Settings: one JSON file in the per-user config directory (atomic, 0600, versioned)."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from urllib.parse import urlparse

from . import hotkey

SCHEMA = 2  # 1 -> 2: added source and realtime (defaults keep the old behaviour)
PASTE_KEYS = ("ctrl+v", "ctrl+shift+v", "shift+insert")
SOURCES = ("remote", "local")


@dataclass(frozen=True)
class Config:
    base_url: str = ""
    api_key: str = ""
    model: str = "whisper-1"
    language: str = ""
    paste_keys: str = "ctrl+v"
    source: str = "remote"  # remote server or the downloaded local model
    realtime: bool = False  # stream audio while speaking and show live text
    # Windows global shortcut (stt/hotkey.py). Added without a schema change: older
    # versions ignore unknown keys, and a missing key means the default.
    hotkey: str = hotkey.DEFAULT
    microphone: str = ""  # a name from stt/mics.py; "" = the system default


def validate(cfg: Config) -> dict[str, str]:
    """Field name -> message for every invalid field (empty when valid).

    Whether the local model is installed is checked when dictation starts."""
    errors: dict[str, str] = {}
    if cfg.source not in SOURCES:
        errors["source"] = "Choose Remote server or Local model"
    if cfg.source == "remote":
        url = urlparse(cfg.base_url.strip())
        if not cfg.base_url.strip():
            errors["base_url"] = "Enter the API base URL, for example https://host/v1"
        elif url.scheme not in ("http", "https") or not url.netloc:
            errors["base_url"] = "Use an http:// or https:// URL"
        if not cfg.model.strip():
            errors["model"] = "Enter a model name, for example whisper-1"
    lang = cfg.language.strip()
    if lang and not (2 <= len(lang) <= 3 and lang.isascii() and lang.isalpha()):
        errors["language"] = "Use a 2-letter language code such as en, or leave empty"
    if cfg.paste_keys not in PASTE_KEYS:
        errors["paste_keys"] = "Choose one of: " + ", ".join(PASTE_KEYS)
    try:
        hotkey.parse(cfg.hotkey)
    except ValueError as exc:
        errors["hotkey"] = str(exc)
    return errors


def clean(cfg: Config) -> Config:
    try:
        keys = hotkey.parse(cfg.hotkey).text  # e.g. "Alt + Ctrl + D" -> "ctrl+alt+d"
    except ValueError:
        keys = cfg.hotkey.strip()  # validate() reports it
    return replace(
        cfg,
        hotkey=keys,
        microphone=cfg.microphone.strip(),
        base_url=cfg.base_url.strip(),
        api_key=cfg.api_key.strip(),
        model=cfg.model.strip(),
        language=cfg.language.strip().lower(),
    )


def load(path: Path) -> tuple[Config, str]:
    """Return the stored config and a warning ('' if none).

    A missing file gives the defaults. An unreadable or invalid file is kept as
    ``config.json.corrupt-<time>`` and the defaults are used, with a warning.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Config(), ""
    except OSError as exc:
        return Config(), f"Cannot read {path}: {exc.strerror}"
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("schema") not in (1, SCHEMA):
            raise ValueError("unknown schema")
        types = {f.name: f.type for f in fields(Config)}
        values = {k: v for k, v in data.items() if k in types}
        # Schema 1 has no source/realtime: the defaults are its behaviour.
        for name, value in values.items():
            expected = bool if types[name] in (bool, "bool") else str
            if type(value) is not expected:
                raise ValueError(f"wrong type for {name}")
        return Config(**values), ""
    except ValueError:
        backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        try:
            path.replace(backup)
        except OSError:
            return Config(), f"Settings file {path} is invalid; defaults are used"
        return Config(), f"Settings file was invalid and was moved to {backup}"


def save(path: Path, cfg: Config) -> None:
    """Write atomically with mode 0600 (the file holds the API key)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = json.dumps({"schema": SCHEMA, **asdict(cfg)}, indent=2).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".config-", dir=path.parent)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ConfigStore:
    """The in-memory copy of the settings file, shared by the UI and the controller."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._cfg, self.warning = load(path)

    def get(self) -> Config:
        with self._lock:
            return self._cfg

    def set(self, cfg: Config) -> None:
        with self._lock:
            save(self.path, cfg)
            self._cfg = cfg
