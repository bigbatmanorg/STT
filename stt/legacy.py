"""Move the folders of an earlier app ID (settings, model, state) to the current one."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

from neutralino import ui

from . import APP_ID, LEGACY_APP_IDS

log = logging.getLogger("stt")
KINDS = ("config", "data", "cache", "state")


def migrate_dirs(env: Mapping[str, str] | None = None) -> list[str]:
    """Rename each old folder to the new one if the new one does not exist yet.

    A rename keeps the downloaded model without copying it. A folder that cannot be
    moved (another file system, permissions) is left in place and reported; STT then
    starts with fresh settings in the new folder.
    """
    new = ui.AppPaths(APP_ID, env=env)
    report = []
    for old_id in LEGACY_APP_IDS:
        old = ui.AppPaths(old_id, env=env)
        for kind in KINDS:
            src, dst = old.location(kind), new.location(kind)
            if not src.is_dir() or dst.exists():
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.rename(src, dst)
            except OSError as exc:
                report.append(f"could not move {src} to {dst}: {exc.strerror}")
                log.warning(report[-1])
                continue
            report.append(f"moved {src} to {dst}")
            log.info(report[-1])
    return report
