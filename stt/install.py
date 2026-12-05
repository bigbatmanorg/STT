"""Per-user integration on Linux: desktop entries and a systemd user service.
(Windows: stt/install_windows.py.)

- ``<APP_ID>.desktop``: the app's identity for XDG portals (needed for paste on
  Wayland) and a menu entry that starts STT or opens its Settings.
- ``<APP_ID>.toggle.desktop``: "STT: Start/stop dictation", the entry to bind a
  global shortcut to (KDE: System Settings > Keyboard > Shortcuts > Add New >
  Application).
- ``stt.service``: starts STT with the graphical session.

Nothing needs root.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import APP_ID, APP_NAME, LEGACY_APP_IDS, AppError
from . import install_windows as windows

UNIT = "stt.service"


def _home(env: dict[str, str]) -> Path:
    return Path(env.get("HOME") or Path.home())


def locations(env: dict[str, str] | None = None) -> dict[str, Path]:
    env = dict(os.environ) if env is None else env
    data = Path(env.get("XDG_DATA_HOME") or _home(env) / ".local/share")
    config = Path(env.get("XDG_CONFIG_HOME") or _home(env) / ".config")
    apps = data / "applications"
    return {
        "entry": apps / f"{APP_ID}.desktop",
        "toggle": apps / f"{APP_ID}.toggle.desktop",
        "unit": config / "systemd/user" / UNIT,
    }


def legacy_entries(env: dict[str, str] | None = None) -> list[Path]:
    """Desktop entries an earlier app ID left behind (the unit name never changed)."""
    apps = locations(env)["entry"].parent
    return [apps / f"{old}{suffix}" for old in LEGACY_APP_IDS for suffix in (".desktop", ".toggle.desktop")]


def ensure_runtime() -> str:
    """The pinned Neutralino window runtime: the bundle's ($NEUTRALINO_RUNTIME), the
    cached one, or downloaded once (2.9 MB, SHA-256 pinned by neutralino-python)."""
    from neutralino import runtime
    from neutralino.errors import NeutralinoError

    try:
        return f"window runtime: {runtime.resolve_binary().path}"
    except runtime.RuntimeIntegrityError:
        pass
    try:
        info = runtime.install()
    except (NeutralinoError, OSError) as exc:
        raise AppError(
            f"Cannot install the window runtime: {exc}. Check the network connection and run 'stt install' again."
        ) from exc
    return f"downloaded the window runtime to {info.path}"


def launcher() -> list[str]:
    """The command that starts this installation: the bundle's ``stt`` script (it sets
    ``STT_LAUNCHER``), else this venv's Python (not resolved). On Windows the
    console-less ``pythonw.exe`` next to it, so no console window opens."""
    bundle = os.environ.get("STT_LAUNCHER", "")
    python = Path(sys.executable).absolute()
    if sys.platform == "win32":
        windowless = python.with_name("pythonw.exe")
        if windowless.is_file():
            python = windowless
        # Windows bundle: a launcher script (stt-launch.py) run by its own Python.
        if bundle and os.path.isabs(bundle) and bundle.endswith(".py") and os.path.isfile(bundle):
            return [str(python), "-I", bundle]
    elif bundle and os.path.isabs(bundle) and os.access(bundle, os.X_OK):
        return [bundle]
    return [str(python), "-m", "stt"]


def _exec(argv: list[str]) -> str:
    """Desktop Entry Exec quoting (spec: reserved characters in double quotes)."""
    out = []
    for arg in argv:
        if any(ord(c) < 0x20 for c in arg):
            raise AppError("The install path contains control characters.")
        arg = arg.replace("%", "%%")
        if all(c.isalnum() or c in "/._-+=:," for c in arg):
            out.append(arg)
        else:
            out.append(
                '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg).replace("\\", "\\\\") + '"'
            )
    return " ".join(out)


def _systemd_quote(arg: str) -> str:
    if all(c.isalnum() or c in "/._-+=:," for c in arg):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_entry(argv: list[str], name: str, comment: str) -> str:
    return "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            f"Name={name}",
            f"Comment={comment}",
            f"Exec={_exec(argv)}",
            "Icon=audio-input-microphone",
            "Terminal=false",
            "Categories=Utility;Accessibility;",
            "StartupNotify=false",
            "",
        ]
    )


def render_unit(argv: list[str]) -> str:
    return "\n".join(
        [
            "[Unit]",
            f"Description={APP_NAME} dictation service",
            "PartOf=graphical-session.target",
            "After=graphical-session.target",
            "",
            "[Service]",
            "ExecStart=" + " ".join(_systemd_quote(a) for a in argv),
            "Restart=on-failure",
            "RestartSec=3",
            "",
            "[Install]",
            "WantedBy=graphical-session.target",
            "",
        ]
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o644)
    tmp.replace(path)


def _systemctl(*args: str) -> None:
    exe = shutil.which("systemctl")
    if exe is None:
        raise AppError("systemctl was not found; start STT from your desktop's autostart instead.")
    result = subprocess.run([exe, "--user", *args], capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        raise AppError(f"systemctl --user {' '.join(args)} failed: {result.stderr.strip()}")


def install(
    enable: bool = True,
    env: dict[str, str] | None = None,
    argv: list[str] | None = None,
    refresh: bool = True,
) -> list[str]:
    if sys.platform == "win32":
        return windows.install(argv or launcher(), enable=enable, env=env)
    if sys.platform != "linux":
        raise AppError("'stt install' supports Linux and Windows only.")
    loc = locations(env)
    argv = argv or launcher()
    report = []
    for path in legacy_entries(env):
        if path.exists():
            path.unlink()
            report.append(f"removed {path} (earlier app ID)")
    # Starting STT while it runs opens the running instance's settings.
    _write(loc["entry"], render_entry(argv, APP_NAME, "Dictation settings"))
    _write(
        loc["toggle"],
        render_entry(
            [*argv, "toggle"],
            f"{APP_NAME}: Start/stop dictation",
            "Press once to record, again to transcribe and paste",
        ),
    )
    _write(loc["unit"], render_unit(argv))
    report += [f"wrote {p}" for p in loc.values()]
    if refresh:
        report.append(refresh_menu_cache())
    if enable:
        _systemctl("daemon-reload")
        _systemctl("enable", UNIT)
        _systemctl("restart", UNIT)  # also picks up a new version after an update
        report.append(f"enabled and (re)started {UNIT}")
    return report


def refresh_menu_cache() -> str:
    """KDE lists desktop entries only after its service cache is rebuilt."""
    exe = shutil.which("kbuildsycoca6") or shutil.which("kbuildsycoca5")
    if exe is None:
        return "no KDE service cache to refresh"
    try:
        result = subprocess.run([exe], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"could not refresh the KDE service cache: {exc}"
    if result.returncode != 0:
        return f"could not refresh the KDE service cache (exit {result.returncode})"
    return "refreshed the KDE service cache"


def uninstall(env: dict[str, str] | None = None, disable: bool = True) -> list[str]:
    if sys.platform == "win32":
        return windows.uninstall(stop=disable, env=env)
    report = []
    if disable and sys.platform == "linux":
        try:
            _systemctl("disable", "--now", UNIT)
            report.append(f"stopped and disabled {UNIT}")
        except AppError as exc:
            report.append(str(exc))
    for path in locations(env).values():
        if path.exists():
            path.unlink()
            report.append(f"removed {path}")
    if disable and sys.platform == "linux":
        try:
            _systemctl("daemon-reload")
        except AppError as exc:
            report.append(str(exc))
        report.append(refresh_menu_cache())
    return report
