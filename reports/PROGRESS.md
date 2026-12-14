# Progress

## 2026-12-05 — Milestone 1 (Linux), code complete, waiting for the user's end-to-end test

Status: code written and verified on Xvfb with a fake server; **not yet verified on the
real KDE Wayland desktop with a real endpoint** (user test pending).

### Done

| Spec item | Evidence |
| --- | --- |
| Config, recorder, transcription client, controller, command channel | 51 unit/integration tests pass (`uv run pytest`) |
| Transcription request format | Test against a real local HTTP server: path, Bearer key, `model`, `language`, `response_format`, WAV file |
| Wayland paste (RemoteDesktop portal) | `tests/test_portal.py`: fake portal on a private `dbus-daemon`; register, consent, restore token, key codes, denial |
| Microphone | Real device: 16 kHz mono negotiated; first audio arrives 0.51 s after open (measured twice) |
| Settings window | Xvfb screenshots: first run, required-field error, unreachable-server error, saved (file 0600), Test connection OK |
| Close hides, `stt settings` reopens, second `stt` opens Settings, `stt quit` exits cleanly and removes the socket | Xvfb run |
| Dictation via `stt toggle` ×2 | Xvfb (X11): real mic → fake server → `xsel` clipboard → `xdotool` Ctrl+V landed in a focused input field |
| `stt install` files | Test in a temporary HOME (entries, unit, quoting); `systemctl` path not run |

### Design changes

- Tray shows gray "starting" until the first audio block, then red: the measured 0.5 s
  device wake-up would otherwise cut off the first word.
- Tray is created after a show/hide of the window: `os.setTray` crashed GTK on a never-shown
  window (runtime 6.11.0, reproduced on Xvfb).

### Not verified

- Real KDE Plasma Wayland: tray icon and menu, notifications, portal consent dialog and
  paste, `wl-copy`, the brief window flash at start-up.
- `stt install` with `systemctl --user enable --now` and start at login.
- Managed build (`neutralino build --mode managed`) with the new `requirements.txt`.
- Real OpenAI-compatible endpoint.
- Windows (milestone 2).

### Next

User end-to-end test (README "Set up"), then fix findings; then milestone 2 (Windows).

## 2026-12-05 — fixes after the user's first test

User test result: endpoint, recording, transcription and clipboard worked. Problems:
no way to bind the shortcut (entry missing in KDE), not one-click, empty tray icon,
paste went to the wrong window (user stopped from the tray menu, not a shortcut).

| Problem | Cause | Fix | Evidence |
| --- | --- | --- | --- |
| Empty tray icon | Runtime prefixes the icon path with its app dir (`/tmp/neutralino-py-…/home/…`) | Icons written to the runtime root, passed as `/icons/…` | Live session: SNI `IconName` = existing file |
| Shortcut not one-click | Command binding in KDE settings | GlobalShortcuts portal + "Set up shortcut" button | Fake-portal tests; live session: portal session up, "not set up yet" |
| Entry missing in KDE picker | KDE cache not rebuilt | `stt install` runs `kbuildsycoca6` | Live cache contains both entries |
| Paste may combine with held keys | Paste sent while Ctrl+Alt still held | Wait for the portal's key release (max 2 s) | Controller and fake-portal tests |

Also fixed: misleading "desktop does not know this app" when no portal runs (GUI check);
test D-Bus auto-started the real portal (six orphan processes from my runs, stopped by PID;
no change found in `kglobalshortcutsrc`).

Tests: 56 passed. Not verified: the KDE shortcut dialog, a real shortcut press, paste
target with the shortcut, the visible tray icon (user check).

## 2026-12-05 — paste never sent: `wl-copy` timeout

User test result: shortcut and recording work; text was not pasted, notification
"'wl-copy' did not finish within 5 s". The journal showed this on every dictation.

| Problem | Cause | Fix | Evidence |
| --- | --- | --- | --- |
| Copy failed, so paste was never sent | `wl-copy` forks a background owner that inherited the stderr pipe; `subprocess.run` waited for EOF until the timeout | stderr to a temporary file, stdout to `/dev/null` (as in the old dictation4me-lite project) | New test with a forking helper: failed before, passes after. Private headless KWin with real `wl-copy`: old way 5.01 s timeout, new 0.00 s, `wl-paste` read-back matches |
| Target may read the old clipboard | Paste sent right after the owner changes | 0.12 s settle before the paste keys (value from the old project) | Code review only |

Tests: 57 passed, ruff clean. Service reinstalled and running (shortcut Meta+L).
Not verified: paste into the focused window on the real desktop (user check).

## 2026-12-05 — status window while recording and transcribing

User result: paste works after the `wl-copy` fix. Request: a small on-screen window
during recording and transcribing with an equalizer animation (idea from the old
dictation4me-lite overlay; no live text).

Phase zero (private nested KWin 6 with XWayland, a KWrite window focused, KWin script
reading `workspace.activeWindow`):

| Variant | Shown each time | Takes focus | Focus back after hide |
| --- | --- | --- | --- |
| Neutralino window, native Wayland | first show only (later shows: no window mapped) | first show | yes |
| Neutralino window, XWayland | yes (5 of 5) | yes, while shown | yes, ~0.02 s |

The old project avoided focus with Qt's no-focus flags on XWayland; the Neutralino
runtime has no such option. Design: XWayland window, hidden before the paste.

| Item | Evidence |
| --- | --- |
| Level meter from real audio (RMS, −60..0 dBFS per block) | `tests/test_recorder.py` (2 new) |
| `DELIVERING` reported after transcription, before copy and paste | `tests/test_controller.py` (2 new, sequence test updated) |
| Window logic: one show per dictation, phases, reset, errors logged | `tests/test_overlay.py` (9) |
| Real window: starting, recording, transcribing, second dictation | Nested KWin: 300×56 each time, screenshots read; focus back to KWrite after hide in 0.02 s |
| Whole service with XWayland | Nested KWin, throwaway profile: settings and status windows created, `stt quit` stops it |

Tests: 70 passed, ruff clean.

Found, not fixed (before this change too): `stt quit` / tray Quit ends the process with
exit code 143; the unit has `Restart=on-failure`, so systemd likely restarts it.

Not verified: the real desktop (fractional scaling, where the window appears, a real
dictation with the window), the real microphone meter; the window position is the
screen centre (positioning needs further native routes).

## 2026-12-05 — status window cropped at 150 % scaling; Quit undone by systemd

User screenshot: the status window content was cut off, with a scrollbar. The display
runs at scale 1.5; XWayland apps get `Xft.dpi: 144`.

| Problem | Cause | Fix | Evidence |
| --- | --- | --- | --- |
| Status window cropped | Window size in X pixels; WebKit zooms text by Xft.dpi and the page container's rem padding pushed the content down | Window size × `Xft.dpi/96` (`xrdb -query`); content fixed to the window edges, all sizes in `vh`, font divided by the scale | Nested KWin with `Xft.dpi: 144`: 450×84, screenshots of all phases read; at 96 dpi 300×56, same layout |
| Settings window 200×200 (since the XWayland switch, last commit) | A window created hidden on X11 kept only the minimum size hint (runtime 6.11.0) | Size × scale and min size = size | Nested KWin, 144 dpi: 900×1080, screenshot read |
| Quit restarted by systemd | Runtime stopped with SIGTERM reports 143; unit has `Restart=on-failure` | A requested stop (tray, `stt quit`, SIGTERM) exits 0 | `tests/test_app.py`; nested KWin: `stt quit` → exit 0; real unit: see below |

Tests: 75 passed, ruff clean.

## 2026-12-05 — Milestone 1b: real-time and local recognition (code complete, user test pending)

Status: all four modes written and verified here (tests, real model, nested KWin GUI
check); **not yet verified by the user on the real desktop with a microphone** (SPEC
task 7). Remote real-time was verified against the lab gateway in phase zero only, not
through the finished app.

### Done

| Spec item | Evidence |
| --- | --- |
| Phase zero (a): model package | Release asset downloaded, SHA-256 matched, unpacked with `zstandard` (1 GiB window, ~1 GB RSS, 5 s); all 8 files match `model.json` |
| Phase zero (a): runtime | PyPI sherpa-onnx 2.0.3 fails (`Missing Input: prompt_index`). Own wheel (D5): offline RTF 0.13–0.21 (en, cs clips), load 1.5–3 s, ~1 GB RSS; streaming paced in real time: first words 1.8–2.9 s, final text 0.30–0.62 s after stop (idle machine) |
| Phase zero (b): lab real-time | One session with a speech clip: first delta 1.3 s, final 0.65 s after stop; sanitized transcript → `tests/fixtures/realtime_transcription_session.json` |
| Config schema 2 + migration | `tests/test_config.py` (12) |
| Model manager (resume, cancel, verify, refuse bad packages) | `tests/test_models.py` (16, local Range server); real archive installed through it in 7.3 s |
| Recorder block feed | `tests/test_recorder.py` (13): every block delivered before `stop()` returns, 44.1 kHz stereo → 16 kHz mono |
| Remote real-time client | `tests/test_realtime.py` (10, local websockets server replaying the fixture): order of messages, all audio bytes, batching, both event-name sets, error event, 401, unreachable, no final text, backlog limit, cancel |
| Local engine | `tests/test_local.py` (8 with a fake sherpa + 1 with the real model in both modes) |
| Controller real-time + D1 | `tests/test_controller.py` (23): live text, failure while recording stops and reports only, failure at the end reported once, mic failure / too short cancel the session, mode fixed per dictation |
| Engines, download job, Test in four modes | `tests/test_engines.py` (11); Settings page built in every model state (`tests/test_app.py`) |
| GUI check (nested KWin, real service, throwaway profile) | Screenshots read: remote, local (missing / partial / downloading 42 % / cancelled / removed / installed), source switch + Save keeps the server fields, Test in all four modes (remote: clear DNS errors; local: real model, both modes) |
| Live status window | Real `Overlay` + real local streaming: compact 300×56 → live 440×100 at 96 dpi, 450×84 → 660×150 at 144 dpi; "Speak now…", words replace the meter, tail of long text, back to compact |
| Download from GitHub | In the real service: Resume from a 200 MB partial with a Range request (31 % → 42 %), Cancel kept 0.3 GB, Remove deleted it |
| Managed build | `packaging/requirements.sh --wheelhouse`, `neutralino build --mode managed`: 8 wheels; installed into a throwaway HOME with CPython 3.14; the installed venv transcribed a clip with the real model |

Tests: 150 passed, 0 skipped (real-model test enabled), ruff clean.

### Problems found and fixed

| Problem | Fix |
| --- | --- |
| Old recipe turned TTS off; the 2.0.3 Python package imports TTS symbols unconditionally | TTS and diarization stay on |
| Wheel contained the build machine's paths (`__FILE__`, `.pc` file) | `-ffile-prefix-map`, build in a neutral directory (`SHERPA_BUILD_DIR`) |
| `linux_x86_64` tag refused by managed builds | `retag_wheel.sh` sets the tag auditwheel finds consistent (`manylinux_2_39`); published as `-p2` |
| Timeout reported as "closed connection" (reader saw the close first) | Record the timeout before closing; same for cancel (no error reported) |
| Button binding to a property that does not exist | Fixed; unit test now builds the whole Settings page in every model state |
| Status said "Ready" with the local model missing | Readiness includes the model; Settings stays open at start then |

### Not verified

- The user's end-to-end test of the four modes with a real microphone on KDE (task 7),
  including the real-time words while speaking and paste into two apps.
- Remote real-time through the finished app against a real server (only the phase-zero
  probe and the fake server).
- A complete 642 MB download from Settings (resume, cancel and remove were run; the full
  install path ran on the real archive from a local file).
- A corrupted download in the real app (covered by `tests/test_models.py`).
- Other machines: the wheel needs glibc ≥ 2.39; Windows has no wheel yet (Milestone 2).

## 2026-12-05 — Settings window: tabs, compact, mode in use

After the user's test (all four modes work): the window was too tall (the shortcut needed
scrolling) and it was not clear which source was in use.

- Two tabs: **Recognition** and **Shortcut**. Window 560×640 (was 600×720), times the
  display scale; smaller inputs, two fields per row.
- Badge at the top: "In use: Remote server / Local model [· real-time]", from the saved
  settings; green when ready, yellow when not set up (e.g. model not downloaded).
- Only the chosen source's panel is shown (bordered). Changing source or real-time shows
  "Not in use yet: press Save to switch." until Save.

Evidence: 150 passed, 1 skipped (real-model test, needs `STT_TEST_MODEL_ROOT`), ruff
clean; new `test_mode_label_names_the_saved_mode`; the page-build test covers the new
tree. GUI check (nested KWin, real service, throwaway profile), screenshots read: 144 dpi
remote, local missing, local installed, switch to local + real-time (note shown), Save
(badge "Local model · real-time", note gone, config written), Shortcut tab without
scrolling; 96 dpi remote, partial download + note (tallest case) and Save (yellow badge,
result line visible).

Not verified: the user's own look at the window on their desktop and scale.

Follow-up (same day): the "Hide window" button was unclear; removed. The title-bar close
button already hides the window to the tray (`windowClose` → hide, `exitProcessOnClose`
false); a line under the status says so. GUI check: `WM_DELETE_WINDOW` sent to the window
(what the close button sends) hid it, the service stayed up, `stt settings` showed it again.
Alt+F4 sent with xdotool did not reach the nested KWin, so the key itself is not verified.

## 2026-12-05 — Milestone 1c: Linux release 0.1.0 (released)

Release `v0.1.0`: https://github.com/bigbatmanorg/STT/releases/tag/v0.1.0 (bundle 76,164,407
bytes, SHA-256 `efab0b3f…e8b1`); repository public.

| Done when | Evidence |
| --- | --- |
| Way 1, `install.sh` | Lab VM (Debian 13, Python 3.13 only, throwaway user with its own systemd user manager and Xvfb): without a terminal it stops with the `apt-get` command; with one, "y" installed the missing `libayatana-appindicator3-1`, then STT; service active from the bundle. After publishing: the real one-liner from raw.githubusercontent.com installed the release asset |
| Way 2, bundle | Unpacked to `~/apps`, `./stt install`: service, menu entries point into the folder |
| Way 3, `uv tool` | From a git copy before publishing and from `git+https://github.com/bigbatmanorg/STT@v0.1.0` after: uv fetched CPython 3.14, `stt install` downloaded the runtime |
| Starts, Settings, Test with the local model | Screenshots read for each way: model downloaded from Settings (52 s), Save, Test in normal and real-time mode; a real English clip recognized in both modes with the bundle's and the uv tool's Python |
| Uninstall | `stt uninstall` left no unit or menu entry in each way |
| User's installation keeps settings and model | `stt install` on the user's machine removed the old entries; on start the config (byte-identical), data (model) and cache folders were moved |

Problems found in the lab and fixed: the first bundle contained the project's venv (a
`python` link into the build machine's home) because `uv python find` returns the project
venv; bytecode, console scripts, `direct_url.json`, uv's sysconfig and tar owners recorded
build-machine paths or names. `bundle.sh` now takes the standalone Python by folder name
and fails on links leaving the bundle, a venv, or any file containing the build folder or
`$HOME`. `install.sh` tried to read from an unopenable `/dev/tty`.

Not verified: Ubuntu, Fedora and other distributions (only Debian 13); non-apt systems get
a list of libraries, not an install. The user must press "Set up shortcut" once again
(the desktop keeps the binding per app ID). Lab side effect: `libayatana-appindicator3-1`
and four small dependencies stay installed on the shared Linux lab VM.

## 2026-12-05 — Milestone 2: Windows (branch `windows`, in progress)

Machine: Windows 11 Pro, i5-1245U, Python 3.14.10 (uv), MSVC 14.44.

| Item | Evidence |
| --- | --- |
| Service starts: settings window, tray, status window process, shortcut | Real start with a throwaway profile; log `shortcut: available=True trigger='Ctrl+Alt+D'` |
| Remote recognition, paste, Ctrl+Alt+D | User test on this machine (reported working) |
| Model download from Settings | User did it in the test instance; installed 1.4 GB, Settings shows "Installed" |
| Local model in the app (the user's error "No module named 'sherpa_onnx'") | Cause: sherpa-onnx declared for Linux only, so `uv run` removed / never installed it. Fix: own Windows wheel + `win32` pin. `uv run stt`: service process has `onnxruntime.dll` loaded, 807 MB, no warning |
| Local recognition, both modes | Real-model test passed; synthetic English clip recognized word for word; Settings Test code path OK in both modes |
| Clipboard (Unicode), hotkey registration and conflict, `SendInput` layout, Run value, Start-menu link, pipe channel | `tests/test_windows.py` on Windows |
| Custom shortcut | Parser, config and switching (incl. refused keys keep the old ones) tested with a fake Win32 layer; real registration tested |

Tests: 169 passed, 8 skipped (Linux-only paths: systemd/desktop entries, `sh` helpers,
`xrdb`, POSIX modes, legacy XDG folders, D-Bus portal). Ruff clean.

Found and fixed: a closed named-pipe server left a listening instance (later `stt toggle`
reached a dead server); patches got CRLF from `core.autocrlf` (`.gitattributes`); the
recognition form would have reset the shortcut on Save.

Incident: before `tests/conftest.py`, the IPC tests used the real pipe name and sent one
`toggle` to the running test instance. I quit that instance (cancels without paste); its
log shows no transcription.

Not verified: the custom shortcut in the real app (user test); `stt install` with enable
(Run value + start) on the real profile; the status window's focus behaviour and DPI
scaling (user saw paste work); the brief settings-window flash at start (Linux GTK
workaround still runs on Windows); a release bundle or managed build for Windows; the
wheel is not published.

Follow-up (same day, user approved): Windows wheel published as
https://github.com/bigbatmanorg/stt-models/releases/tag/runtime-sherpa-onnx-2.0.3-win-p1
(wheel, patches, `build_wheel.ps1`, `SHA256SUMS`) and pinned by URL + SHA-256. `uv sync`
downloaded it from the release; 169 passed, 8 skipped (real-model test included).
Branch `windows` pushed. A fresh clone on another Windows machine is not verified.

## 2026-12-05 — Windows: taking over shortcuts Windows already uses

User test: `win+h` was refused ("Another program already uses this key combination";
Windows voice typing owns it). Request: take over such shortcuts.

When `RegisterHotKey` refuses the keys, STT installs a low-level keyboard hook
(`WH_KEYBOARD_LL`, `stt/win32.py` `KeyboardHook`) that withholds exactly that combination
(exact modifiers; injected keys pass, so STT's own Ctrl+V never triggers it) and reports
an unassigned key (vk E8) so a lone Win or Alt release does not open the Start menu or a
menu bar. Settings shows "Win+H (taken over from Windows or another program)". Windows
keeps Win+L and Ctrl+Alt+Delete for itself; Settings refuses them with a message.

Evidence: 175 passed, 8 skipped; filter decisions (`ComboFilter`) and switching with fakes;
the real hook installs and uninstalls. Not verified: a physical Win+H press (synthetic
input is injected and ignored by design: user test); keys pressed while an
administrator window has focus.

## 2026-12-05 — Release 0.2.0 (Linux + Windows): published

User tested the Windows build and asked for the merge and a release. `windows` was
fast-forwarded into `master` (one codebase: platform code is chosen at run time).

| Item | Evidence |
| --- | --- |
| Version 0.2.0 | `stt/__init__.py`, `app.toml`, `pyproject.toml`; `tests/test_metadata.py` |
| Windows bundle (`packaging/bundle_windows.ps1`) | `stt-windows-x86_64.zip`, 47.8 MB: standalone CPython 3.14.10, locked wheels (hashes), STT wheel, runtime; checks: own prefix, `--version`, imports, no file records the build folder or the home folder |
| `install.ps1` from a local release folder into a throwaway profile | Unpacked, `stt install`: Start-menu link, `Run` value `pythonw.exe -I …\stt-launch.py`, started windowless (no console process), log written, shortcut registered, `stt.cmd settings` answered, local model recognized the English clip with the bundle's Python; `stt.cmd uninstall` quit it and removed link and `Run` value |
| C++ runtime | `dumpbin /dependents`: sherpa-onnx, ONNX Runtime and the window runtime need none; others need only `VCRUNTIME140.dll`, which the bundled Python carries |

Found and fixed: started by `stt install`, STT logged into NUL (output redirected, so
stderr existed); now any `pythonw.exe` start logs to the file. uv on this machine fails
on its `3.14` link after installing Python; the bundle script checks the folder instead.

Linux part, done on the user's Debian 13 / KDE machine (SSH access given by the user), in a
separate clone at `6b7093c` (the live checkout and running service were not touched):

| Item | Evidence |
| --- | --- |
| Linux tests | `uv run pytest` with the real model and clip: 182 passed, 10 skipped (all Windows-only). They found a bug: `windowless()` split a Windows path on Linux. Fixed in `6b7093c`. |
| Linux bundle (`packaging/bundle.sh`) | `stt-linux-x86_64.tar.gz`, 73 MB, SHA-256 `0069cf23…35c9`; unpacked into a temporary folder: `stt --version` 0.2.0, `sherpa_onnx`, `stt.app` and `sounddevice` import from the bundle, no file names the home folder |
| Windows bundle rebuilt at `6b7093c` | `stt-windows-x86_64.zip`, SHA-256 `2abcf58a…bc99`; unzipped: started by `pythonw.exe` → `windowless()` is true, imports work, `stt.cmd --version` 0.2.0 |
| Release `v0.2.0` (tag at `6b7093c`, latest) | Both bundles + `SHA256SUMS`; downloaded again through `releases/latest/download`: `sha256sum -c` OK for both |

Not verified: a Windows machine without Visual Studio (inspection only); `install.ps1` from
the real download URL (the assets it fetches were checked, the script ran only from a local
folder); installing the Linux bundle with `install.sh` (bundle unpacked and imported only).

## 2026-12-14 — Tk rewrite of the windows (branch `tk`, Linux; user test pending)

User report: the app gets stuck, is laggy, cannot choose the microphone properly; wish:
plain Python with well-styled ttk. Decisions (asked): keep all four modes, keep a tray
icon, Linux first.

Found on the user's machine before changing anything:

| Problem | Cause (evidence) |
| --- | --- |
| Wrong / no microphone | PortAudio lists only ALSA cards; "default" = first card (eMeet USB), not PipeWire's default; Bluetooth source absent. Journal after boot: "No microphone was found" twice |
| Heavy, laggy | Two WebKit windows: journal "522.1M memory peak" for the service; meter redrawn through RPC |
| Stuck at stop | Journal: `StartupError: application is not started` in a notify thread, then "Fatal Python error … at interpreter shutdown", core dump |

Done:

| Item | Evidence |
| --- | --- |
| Tk settings window, status window, tray, notifications; Neutralino removed (dependency, `app.toml`, `app.py`, runtime download, exported skills) | `stt/app.py` + `stt/overlay.py` (1,184 lines on Neutralino) became `app.py`, `settings.py`, `overlay.py`, `tray.py`, `theme.py` on Tk; `uv run pytest`: 183 passed, 11 skipped (10 Windows-only, 1 needs the real model) |
| Microphone choice (`stt/mics.py`) | Private headless KWin + fake server: setting "Ryzen HD Audio … Analog" → `pactl list source-outputs` shows STT on source 61 (that microphone), default → 60; WAV of the dictation reached the server; clean exit code 0 |
| Status window | Screenshots on the headless KWin at 150 %: recording (meter, timer) and transcribing; `Override Redirect State: yes`; placed bottom centre |
| Settings window | Screenshots (dark, 150 %): both tabs; unit tests: builds in every model state, Save validates and stores, microphone kept across refresh |
| Linux bundle (`packaging/bundle.sh`, no runtime step) | Built: 70 MB. Unpacked and run on the headless KWin from the bundle's own Python: three dictations to the fake server, 60 MB resident memory, 3 threads when idle, exit code 0 |
| Tray | Fake tray host on a private bus: registration, icon pixels, tooltip, menu layout, clicks, notifications |

Not verified (user check on the real desktop): the tray icon and its menu in Plasma, the
notification, the shortcut and paste with the new process (unchanged code), the real-time
layout with a real engine, light theme, memory use over a day. Windows: nothing checked;
no tray icon there yet.

## 2026-12-14 — Tk version on Windows (code complete, not released)

Machine: Windows 11 Pro, 1920×1080 at 150 %, dark mode, Python 3.14.10. The real app ran
with a throwaway profile, a fake local server, the real microphone and a target window of
the test's own.

Worked unchanged: start, Settings, Ctrl+Alt+D, recording, paste with Czech letters, the
status window keeps the focus in the target window, second start opens Settings, `stt quit`
exits 0.

| Problem found | Cause | Fix |
| --- | --- | --- |
| Windows blurred | Process not DPI aware, scale always 1.0 | `win32.enable_dpi_awareness`, `display_scale` from Windows |
| No tray icon; errors only in the log | Not written for Windows | `stt/tray_windows.py` |
| Light windows on a dark desktop | Setting was read by the Linux tray only | Read from the registry; dark title bar |
| One microphone listed 11 times, also "PC Speaker" | PortAudio lists each device per audio system | DirectSound devices only |
| Microphones connected later not found until a restart | PortAudio reads devices once | Restarted before each use, never while recording |
| Settings partly under the taskbar | Windows' cascade placement | Centred in the work area |
| 3 tests failed on Windows | Posix paths; fake `parec` is a `#!` script | Paths test made portable; the two `parec` tests run on Linux only |

Evidence: `uv run pytest` 185 passed, 13 skipped (12 Linux-only, 1 needs the real model), ruff clean. Screenshots read: both Settings tabs, status window
(recording, live words), tray menu. Explorer reports the icon's position
(`Shell_NotifyIconGetRect`). Idle: 0.02–0.08 s CPU in 5 s, 70 MB. Bundle built
(43.4 MB), unpacked and started with its own `pythonw.exe`: a real-time dictation with the
microphone chosen by name against a fake server, text pasted, log written, exit code 0. First start after unpacking about 5 s, later 0.4–2.6 s.

Not verified: the local model on Windows with Tk (needs the 0.64 GB download; unchanged
code, its library loads); a real server; a notification seen on screen (Windows accepted
it); connecting a microphone or changing the default while STT runs; a second monitor with
another scale; `stt install` and `install.ps1` with Tk; Linux after these changes (the
shared edits are in `app.py`, `mics.py`, `overlay.py`, `settings.py`).

## 2026-12-14 — Release 0.3.0 (Tk, both systems; uv installers)

The user tested the Tk version on Linux (reported working) and asked for the release and
for simpler installers.

| Item | Evidence |
| --- | --- |
| `install.ps1` | Windows 11, throwaway profile, no uv on PATH: uv and STT installed, Start menu link and `Run` value written, STT started; run again while STT ran: quit, replaced, started; folder of a 0.2.0 bundle removed; uninstall left no process, link or `Run` value. Python download checked separately |
| `install.sh` | Ran under `dash` with stand-in commands: all packages present, some missing, no apt, apt failing, uv missing, not Linux. The wheel's dependencies resolve for Linux x86_64, glibc 2.39 |

Not verified: `install.sh` on a real Linux machine (the lab was not reachable from this PC:
host key mismatch), an upgrade from 0.2.0 there, and Linux with the shared changes of the
Windows check (the user tested Linux; which revision is not recorded).
