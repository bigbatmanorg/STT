"""Per-user folders of the app (the same places releases up to 0.2.0 used).

Linux (XDG): ``~/.config/<id>``, ``~/.local/share/<id>``, ``~/.cache/<id>``,
``~/.local/state/<id>`` (log in ``<state>/log``). Windows: ``%APPDATA%\\<id>\\{data,config}``
and ``%LOCALAPPDATA%\\<id>\\{cache,state,log}``. Relative ``XDG_*`` values are ignored.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import sys
from collections.abc import Mapping
from pathlib import Path

KINDS = ("config", "data", "cache", "state", "log")


class AppPaths:
    def __init__(self, app_id: str, env: Mapping[str, str] | None = None, platform: str | None = None):
        self.app_id = app_id
        self._env = dict(os.environ if env is None else env)
        self._windows = (platform or sys.platform) == "win32"
        self._isabs = ntpath.isabs if self._windows else posixpath.isabs

    def _base(self, key: str, *fallback: str) -> Path:
        value = self._env.get(key, "")
        if value and self._isabs(value):
            return Path(value)
        home = self._env.get("USERPROFILE" if self._windows else "HOME", "")
        return (Path(home) if home and self._isabs(home) else Path.home()).joinpath(*fallback)

    def location(self, kind: str) -> Path:
        """Where the folder is; does not create it."""
        if kind not in KINDS:
            raise ValueError(kind)
        if self._windows:
            if kind in ("data", "config"):
                return self._base("APPDATA", "AppData", "Roaming") / self.app_id / kind
            return self._base("LOCALAPPDATA", "AppData", "Local") / self.app_id / kind
        if kind == "log":
            return self.location("state") / "log"
        key, fallback = {
            "config": ("XDG_CONFIG_HOME", (".config",)),
            "data": ("XDG_DATA_HOME", (".local", "share")),
            "cache": ("XDG_CACHE_HOME", (".cache",)),
            "state": ("XDG_STATE_HOME", (".local", "state")),
        }[kind]
        return self._base(key, *fallback) / self.app_id

    def _made(self, kind: str) -> Path:
        path = self.location(kind)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    @property
    def config_dir(self) -> Path:
        return self._made("config")

    @property
    def data_dir(self) -> Path:
        return self._made("data")

    @property
    def cache_dir(self) -> Path:
        return self._made("cache")
