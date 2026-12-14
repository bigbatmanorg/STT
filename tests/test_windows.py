"""Windows support: shortcut text, shortcut switching, Win32 clipboard / hotkey / keys,
named-pipe channel, start at sign-in. Real Win32 tests run on Windows only."""

import secrets
import subprocess
import sys
import time
import types

import pytest

from stt import AppError, hotkey, ipc
from stt.config import Config, clean, load, save, validate

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows API")


@windows_only
def test_display_scale_and_work_area():
    """In a process of its own: DPI awareness cannot be taken back."""
    code = (
        "from stt import win32, overlay; before = overlay.display_scale({}); win32.enable_dpi_awareness();"
        "print(before, overlay.display_scale({}) == win32.user32.GetDpiForSystem() / 96, *win32.work_area())"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    before, scaled, _x, _y, width, height = done.stdout.split()
    assert (before, scaled) == ("1.0", "True") and int(width) > 0 and int(height) > 0


# ------------------------------------------------------------------ shortcut text


@pytest.mark.parametrize(
    "text, normalized, label, mods, vk",
    [
        ("ctrl+alt+d", "ctrl+alt+d", "Ctrl+Alt+D", 0x3, ord("D")),
        (" Alt + Ctrl + D ", "ctrl+alt+d", "Ctrl+Alt+D", 0x3, ord("D")),
        ("ctrl+shift+space", "ctrl+shift+space", "Ctrl+Shift+Space", 0x6, 0x20),
        ("win+alt+1", "alt+win+1", "Alt+Win+1", 0x9, ord("1")),
        ("f9", "f9", "F9", 0, 0x78),
        ("control+f24", "ctrl+f24", "Ctrl+F24", 0x2, 0x87),
        ("pause", "pause", "Pause", 0, 0x13),
    ],
)
def test_hotkey_parse(text, normalized, label, mods, vk):
    key = hotkey.parse(text)
    assert (key.text, key.label, key.modifiers, key.vk) == (normalized, label, mods, vk)


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "joined with +"),
        ("ctrl+", "joined with +"),
        ("d", "Add ctrl"),
        ("shiftt+d", "Unknown modifier"),
        ("ctrl+ctrl+d", "twice"),
        ("ctrl+ž", "Unknown key"),
        ("ctrl+f25", "Unknown key"),
        ("win+l", "Windows keeps"),
        ("alt+ctrl+delete", "Windows keeps"),
    ],
)
def test_hotkey_parse_refuses(text, message):
    with pytest.raises(ValueError, match=message):
        hotkey.parse(text)


def test_config_hotkey_default_validation_and_cleaning(tmp_path):
    assert Config().hotkey == "ctrl+alt+d"
    assert "hotkey" in validate(Config(hotkey="q"))
    assert clean(Config(hotkey="Shift + Ctrl + Space")).hotkey == "ctrl+shift+space"
    # A settings file from 0.1.0 has no hotkey: the default applies, schema unchanged.
    path = tmp_path / "config.json"
    path.write_text('{"schema": 2, "base_url": "http://h/v1"}', encoding="utf-8")
    assert load(path) == (Config(base_url="http://h/v1"), "")
    save(path, Config(hotkey="alt+q"))
    assert load(path)[0].hotkey == "alt+q"


# ------------------------------------------------------------------ shortcut switching


class FakeHotkey:
    taken: set = set()
    live: list = []

    def __init__(self, modifiers, vk, on_press):
        self.combo, self.on_press, self.error = (modifiers, vk), on_press, ""

    def start(self):
        if self.combo in FakeHotkey.taken or self.combo in [h.combo for h in FakeHotkey.live]:
            self.error = "Another program already uses this key combination."
            return False
        FakeHotkey.live.append(self)
        return True

    def close(self):
        FakeHotkey.live.remove(self)


class FakeHook(FakeHotkey):
    fails = False

    def start(self):
        if FakeHook.fails:
            self.error = "hook refused"
            return False
        FakeHotkey.live.append(self)
        return True


@pytest.fixture
def fake_win32(monkeypatch):
    FakeHotkey.taken, FakeHotkey.live, FakeHook.fails = set(), [], False
    released = []
    fake = types.ModuleType("stt.win32")
    fake.Hotkey = FakeHotkey
    fake.KeyboardHook = FakeHook
    fake.MODIFIER_KEYS = (0x10, 0x11)
    fake.wait_keys_released = lambda keys, timeout: released.append(keys) or True
    fake.released = released
    monkeypatch.setitem(sys.modules, "stt.win32", fake)
    import stt

    monkeypatch.setattr(stt, "win32", fake, raising=False)
    return fake


def make_shortcut(keys="ctrl+alt+d"):
    from stt.shortcut import WindowsShortcut

    pressed, statuses = [], []
    s = WindowsShortcut(on_activate=lambda: pressed.append(1), on_status=statuses.append, keys=keys)
    return s, pressed, statuses


def test_shortcut_registers_configured_keys(fake_win32):
    s, pressed, statuses = make_shortcut("ctrl+shift+space")
    s.start()
    assert statuses[-1].available and statuses[-1].trigger == "Ctrl+Shift+Space"
    assert [h.combo for h in FakeHotkey.live] == [(0x6, 0x20)]
    FakeHotkey.live[0].on_press()
    assert pressed == [1]
    assert s.wait_released(1.0)
    assert fake_win32.released == [(0x10, 0x11, 0x20)]
    s.close()
    assert FakeHotkey.live == []


def test_change_switches_keys(fake_win32):
    s, _, statuses = make_shortcut()
    s.start()
    assert s.change("alt+q") == "Alt+Q"
    assert [h.combo for h in FakeHotkey.live] == [(0x1, ord("Q"))]
    assert statuses[-1].trigger == "Alt+Q"


def test_change_to_keys_windows_uses_takes_them_over(fake_win32):
    s, pressed, statuses = make_shortcut()
    s.start()
    FakeHotkey.taken = {(0x8, ord("H"))}  # Win+H: Windows voice typing
    assert s.change("win+h") == "Win+H (taken over from Windows or another program)"
    assert [(type(h), h.combo) for h in FakeHotkey.live] == [(FakeHook, (0x8, ord("H")))]
    assert statuses[-1].available and statuses[-1].trigger.startswith("Win+H")
    FakeHotkey.live[0].on_press()
    assert pressed == [1]
    assert s.change("ctrl+alt+d") == "Ctrl+Alt+D"  # back to a free one: no hook left
    assert [type(h) for h in FakeHotkey.live] == [FakeHotkey]


def test_change_keeps_the_old_keys_when_taking_over_fails(fake_win32):
    s, _, statuses = make_shortcut()
    s.start()
    FakeHotkey.taken, FakeHook.fails = {(0x1, ord("Q"))}, True
    with pytest.raises(
        AppError, match="Alt\\+Q could not be registered.*hook refused.*Ctrl\\+Alt\\+D is still in use"
    ):
        s.change("alt+q")
    assert [h.combo for h in FakeHotkey.live] == [(0x3, ord("D"))]
    assert statuses[-1].trigger == "Ctrl+Alt+D"


def test_change_refuses_bad_text_and_keeps_keys(fake_win32):
    s, _, _ = make_shortcut()
    s.start()
    with pytest.raises(AppError, match="Add ctrl"):
        s.change("q")
    assert [h.combo for h in FakeHotkey.live] == [(0x3, ord("D"))]


def test_taken_at_start_is_taken_over(fake_win32):
    FakeHotkey.taken = {(0x3, ord("D"))}
    s, _, statuses = make_shortcut()
    s.start()
    assert statuses[-1].available and "taken over" in statuses[-1].trigger


def test_failure_at_start_is_reported_and_bind_retries(fake_win32):
    FakeHotkey.taken, FakeHook.fails = {(0x3, ord("D"))}, True
    s, _, statuses = make_shortcut()
    s.start()
    assert not statuses[-1].available and "Another program" in statuses[-1].message
    with pytest.raises(AppError, match="could not be registered"):
        s.bind()
    FakeHotkey.taken = set()
    assert s.bind() == "Ctrl+Alt+D"


def test_invalid_saved_keys_fall_back_to_the_default(fake_win32):
    s, _, statuses = make_shortcut("nonsense")
    s.start()
    assert statuses[-1].trigger == "Ctrl+Alt+D"


# ------------------------------------------------------------------ real Win32


@windows_only
def test_input_struct_matches_the_win32_layout():
    import ctypes

    from stt import win32

    assert ctypes.sizeof(win32.INPUT) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
    events = win32.key_events(win32.PASTE_KEYS["shift+insert"])
    flags = [(e.u.ki.wVk, e.u.ki.dwFlags) for e in events]
    # Shift down, Insert down (extended), Insert up, Shift up.
    assert flags == [(0x10, 0), (0x2D, 1), (0x2D, 3), (0x10, 2)]
    assert all(e.u.ki.wScan for e in events)


@windows_only
def test_clipboard_round_trip_restores_the_users_text():
    from stt import win32

    before = win32.get_clipboard()
    try:
        text = "Příliš žluťoučký kůň 🐎 — test " + secrets.token_hex(4)
        win32.set_clipboard(text)
        assert win32.get_clipboard() == text
    finally:
        win32.set_clipboard(before)


@windows_only
def test_hotkey_registration_and_conflict():
    from stt import win32

    combo = (win32.MOD_CONTROL | win32.MOD_ALT | win32.MOD_SHIFT, 0x87)  # Ctrl+Alt+Shift+F24
    first = win32.Hotkey(*combo, on_press=lambda: None)
    assert first.start(), first.error
    try:
        second = win32.Hotkey(*combo, on_press=lambda: None)
        assert not second.start()
        assert "Another program" in second.error
    finally:
        first.close()
    third = win32.Hotkey(*combo, on_press=lambda: None)  # free again after close
    assert third.start(), third.error
    third.close()


@windows_only
def test_combo_filter_withholds_only_the_exact_shortcut():
    from stt import win32

    win, ctrl, h = win32.MOD_WIN, win32.MOD_CONTROL, ord("H")
    f = win32.ComboFilter(win, h)
    assert f.event(ord("J"), True, False, win) == (False, False, False)  # other key
    assert f.event(h, True, False, 0) == (False, False, False)  # plain h: typing
    assert f.event(h, True, False, win | ctrl) == (False, False, False)  # other combo
    assert f.event(h, True, True, win) == (False, False, False)  # injected (our paste)
    assert f.event(h, True, False, win) == (True, True, True)  # pressed; mask the Win key
    assert f.event(h, True, False, win) == (True, False, False)  # auto-repeat
    assert f.event(h, False, False, 0) == (True, False, False)  # its release
    assert f.event(h, False, False, 0) == (False, False, False)  # a later lone release
    ctrl_shift = win32.ComboFilter(ctrl | win32.MOD_SHIFT, 0x20)
    assert ctrl_shift.event(0x20, True, False, ctrl | win32.MOD_SHIFT) == (True, True, False)  # no mask


@windows_only
def test_keyboard_hook_installs_and_removes():
    from stt import win32

    hook = win32.KeyboardHook(win32.MOD_CONTROL | win32.MOD_ALT | win32.MOD_SHIFT, 0x87, lambda: None)
    assert hook.start(), hook.error
    assert hook._thread.is_alive()
    hook.close()
    assert not hook._thread.is_alive()


@windows_only
def test_closed_pipe_server_leaves_no_listener():
    server = ipc.CommandServer(lambda cmd: "ok")
    server.start()
    assert ipc.send("ping") == "ok"
    server.close()
    started = time.monotonic()
    with pytest.raises(AppError, match="not running"):
        ipc.send("ping", timeout=2)
    assert time.monotonic() - started < 1.5  # refused at once, not a dead server's timeout


# ------------------------------------------------------------------ start at sign-in


@pytest.fixture
def run_key():
    key = rf"Software\stt-test-{secrets.token_hex(4)}"
    yield key
    import winreg

    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        pass


@windows_only
def test_run_value_round_trip(run_key):
    from stt import install_windows as w

    command = w.command_line([r"C:\Program Files\x y\pythonw.exe", "-m", "stt"])
    assert command == '"C:\\Program Files\\x y\\pythonw.exe" -m stt'
    w.set_run_value(command, run_key)
    assert w.get_run_value(run_key) == command
    assert w.delete_run_value(run_key)
    assert w.get_run_value(run_key) is None
    assert not w.delete_run_value(run_key)


@windows_only
def test_install_without_enable_writes_only_the_start_menu_link(tmp_path, run_key):
    import subprocess

    from stt import install_windows as w

    env = {"APPDATA": str(tmp_path)}
    target = sys.executable
    report = w.install([target, "-m", "stt"], enable=False, env=env, run_key=run_key)
    link = w.start_menu_link(env)
    assert report == [f"wrote {link}"]
    assert link.is_file()
    read = subprocess.run(
        [
            w._powershell(),
            "-NoProfile",
            "-Command",
            "$l=(New-Object -ComObject WScript.Shell).CreateShortcut($env:L); $l.TargetPath; $l.Arguments",
        ],
        env={**__import__("os").environ, "L": str(link)},
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.splitlines()
    assert read == [target, "-m stt"]
    assert w.get_run_value(run_key) is None
    assert w.uninstall(stop=False, env=env, run_key=run_key) == [f"removed {link}"]
    assert not link.exists()


def test_windowless_means_pythonw_or_no_stderr(monkeypatch):
    from stt import app

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(app, "Path", __import__("pathlib").PureWindowsPath)
    monkeypatch.setattr(sys, "executable", r"C:\b\python\python.exe")
    assert not app.windowless()
    # `stt install` starts pythonw.exe with its output on NUL: still no console to read.
    monkeypatch.setattr(sys, "executable", r"C:\b\python\pythonw.exe")
    assert app.windowless()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "executable", "/usr/bin/python3")
    assert not app.windowless()
    monkeypatch.setattr(sys, "stderr", None)
    assert app.windowless()


@windows_only
def test_launcher_of_the_windows_bundle(tmp_path, monkeypatch):
    from stt.install import launcher

    script = tmp_path / "stt-launch.py"
    script.write_text("")
    monkeypatch.setenv("STT_LAUNCHER", str(script))
    exe, *rest = launcher()
    assert exe.lower().endswith("pythonw.exe") and rest == ["-I", str(script)]
    monkeypatch.setenv("STT_LAUNCHER", "relative/stt-launch.py")
    assert launcher()[1:] == ["-m", "stt"]


@windows_only
def test_launcher_uses_the_windowless_python():
    from stt.install import launcher

    exe, *rest = launcher()
    assert exe.lower().endswith("pythonw.exe") and rest == ["-m", "stt"]
