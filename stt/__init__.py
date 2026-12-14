"""STT: push-to-talk dictation, recognized by a server or a local model."""

from __future__ import annotations

# The version is also in pyproject.toml; tests/test_metadata.py keeps them equal.
APP_ID = "io.github.bigbatmanorg.stt"
APP_NAME = "STT"
VERSION = "0.2.0"
# Earlier IDs whose folders are moved to APP_ID's on start (stt/legacy.py).
LEGACY_APP_IDS = ("org.example.stt",)


class AppError(Exception):
    """An error with a message meant for the user (what failed and what to do)."""
