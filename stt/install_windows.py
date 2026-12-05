"""Per-user integration on Windows (nothing needs administrator rights).

- ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run``, value ``STT``: starts STT
  at sign-in (listed in Task Manager > Startup apps, where the user can turn it off).
- ``STT.lnk`` in the user's Start menu: starts STT or opens the running one's Settings.

The command is ``pythonw.exe -m stt`` (no console window).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from . import APP_NAME, AppError

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = APP_NAME
STOP_TIMEOUT = 15.0


def start_menu_link(env: dict[str, str] | None = None) -> Path:
    env = dict(os.environ) if env is None else env
    appdata = env.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk"


def command_line(argv: list[str]) -> str:
    return subprocess.list2cmdline(argv)


def set_run_value(command: str, key: str = RUN_KEY, name: str = RUN_VALUE) -> None:
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
        winreg.SetValueEx(handle, name, 0, winreg.REG_SZ, command)


def get_run_value(key: str = RUN_KEY, name: str = RUN_VALUE) -> str | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            value, _ = winreg.QueryValueEx(handle, name)
    except FileNotFoundError:
        return None
    return str(value)


def delete_run_value(key: str = RUN_KEY, name: str = RUN_VALUE) -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.DeleteValue(handle, name)
    except FileNotFoundError:
        return False
    return True


def _powershell() -> str:
    root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
    return str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


# Values travel in environment variables, never inside the script text.
LINK_SCRIPT = """
$ErrorActionPreference = 'Stop'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:STT_LINK)
$link.TargetPath = $env:STT_TARGET
$link.Arguments = $env:STT_ARGS
$link.WorkingDirectory = $env:STT_WORKDIR
$link.Description = $env:STT_DESCRIPTION
$link.Save()
"""


def write_link(path: Path, argv: list[str], description: str) -> None:
    """A Start-menu shortcut (.lnk) through the Windows Script Host COM object."""
    path.parent.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "STT_LINK": str(path),
        "STT_TARGET": argv[0],
        "STT_ARGS": command_line(argv[1:]),
        "STT_WORKDIR": str(Path(argv[0]).parent),
        "STT_DESCRIPTION": description,
    }
    try:
        result = subprocess.run(
            [_powershell(), "-NoProfile", "-NonInteractive", "-Command", LINK_SCRIPT],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AppError(f"Cannot create the Start menu shortcut {path}: {exc}") from exc
    if result.returncode != 0 or not path.is_file():
        raise AppError(f"Cannot create the Start menu shortcut {path}: {result.stderr.strip()[:300]}")


def stop_running(timeout: float = STOP_TIMEOUT) -> bool:
    """Ask a running STT to quit and wait until it is gone. False when none ran."""
    from . import ipc

    try:
        ipc.send("quit")
    except AppError:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        lock = ipc.InstanceLock()
        if lock.acquire():
            lock.release()
            return True
        time.sleep(0.2)
    raise AppError("The running STT did not quit in time; quit it from its tray menu and try again.")


def start_detached(argv: list[str]) -> None:
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
        cwd=str(Path(argv[0]).parent),
    )


def install(
    argv: list[str], enable: bool = True, env: dict[str, str] | None = None, run_key: str = RUN_KEY
) -> list[str]:
    if sys.platform != "win32":
        raise AppError("This installer is for Windows.")
    link = start_menu_link(env)
    write_link(link, argv, "Push-to-talk dictation")
    report = [f"wrote {link}"]
    if enable:
        set_run_value(command_line(argv), run_key)
        report.append(rf"start at sign-in: HKCU\{run_key} value {RUN_VALUE}")
        if stop_running():
            report.append("stopped the running STT")
        start_detached(argv)  # also picks up a new version after an update
        report.append("started STT (tray icon)")
    return report


def uninstall(stop: bool = True, env: dict[str, str] | None = None, run_key: str = RUN_KEY) -> list[str]:
    report = []
    if stop:
        try:
            if stop_running():
                report.append("stopped the running STT")
        except AppError as exc:
            report.append(str(exc))
    if delete_run_value(run_key):
        report.append(rf"removed start at sign-in (HKCU\{run_key} value {RUN_VALUE})")
    link = start_menu_link(env)
    if link.exists():
        link.unlink()
        report.append(f"removed {link}")
    return report
