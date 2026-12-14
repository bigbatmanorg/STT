# STT — specification and roadmap

Version 2 — 2026-12-05: milestone 1b (real-time and local recognition) approved.

## Goal

Press a keyboard shortcut, speak, press it again: the speech is transcribed by a remote
OpenAI-compatible `/v1/audio/transcriptions` endpoint and the text is put on the
clipboard and pasted into the input that had focus.

## Workflow

1. The app runs in the background as a per-user service, with a tray icon.
2. First press of the shortcut: recording starts from the default microphone. The tray
   icon turns red and a small status window appears (red dot, "Recording", a level
   meter from the real microphone, a timer).
3. Second press: recording stops. The tray icon and the status window turn amber
   ("Transcribing", animated dots) while the audio is sent. The status window hides
   before the paste.
4. The returned text is copied to the clipboard and a paste keystroke (default Ctrl+V)
   is sent to the focused window. The tray icon returns to idle.
5. Errors (no settings, microphone, network, server, paste) are shown as a desktop
   notification and in the tray menu. The text is never lost silently: if paste fails it
   is still on the clipboard.

## Components

| Part | Linux (milestone 1) | Windows (milestone 2) |
| --- | --- | --- |
| Shortcut | XDG GlobalShortcuts portal, one click in Settings; fallback: bind `stt toggle` | Global hotkey registered by the service |
| Service | systemd user unit `stt.service` (`stt install`) | Startup-folder entry |
| Tray, settings window | Since 2026-12-14: tray = StatusNotifierItem + DBusMenu over D-Bus (`stt/tray.py`), settings = Tk/ttk (`stt/settings.py`). Before: Neutralino | Tk settings; tray not done yet |
| Status window | Since 2026-12-14: Tk override-redirect window (never focused), bottom centre of the primary monitor; X11 or XWayland. Before: second Neutralino window | same (to verify) |
| Recording | Since 2026-12-14: `parec` (PipeWire/PulseAudio source chosen in Settings, default = the desktop's), PortAudio only without a sound server; 16-bit PCM WAV in memory | `sounddevice` (PortAudio) |
| Transcription | `urllib` multipart POST | same |
| Clipboard | Wayland `wl-copy`; X11 `xclip` or `xsel` | Win32 clipboard |
| Paste | Wayland: XDG RemoteDesktop portal (asks once); X11: `xdotool` | `SendInput` |
| Command channel | Unix socket in `$XDG_RUNTIME_DIR` (private directory) | Named pipe |

`stt toggle`, `stt settings` and `stt quit` talk to the running service. A second
`stt` start opens the settings window of the running instance.

## Settings

Stored in `<config dir>/config.json` (`~/.config/io.github.bigbatmanorg.stt/` on Linux; until 0.1.0 `org.example.stt`, moved on start), file mode
0600, atomic writes, schema version 1.

| Field | Meaning | Default |
| --- | --- | --- |
| `base_url` | API base, e.g. `https://host/v1` (or the full `/audio/transcriptions` URL) | empty (required) |
| `api_key` | Sent as `Authorization: Bearer`; empty sends none | empty |
| `model` | Model name | `whisper-1` |
| `language` | ISO-639-1 code; empty lets the server detect it | empty |
| `paste_keys` | `ctrl+v`, `ctrl+shift+v` (terminals) or `shift+insert` | `ctrl+v` |

The API key is stored in plain text in a private file (no keyring).

## Limits

- Recordings shorter than 0.3 s are discarded (double press).
- Recording stops by itself at 24 MB of audio (the OpenAI upload limit is 25 MB) or
  10 minutes, then transcribes.
- Request timeout: 120 s. One request per recording; no retries.
- A press while transcribing is ignored with a notification.

## Out of scope

A microphone picker, history, keyring storage, auto-update, hybrid recognition (live
preview from one model, final text from another), typing text into the target while
speaking (the text is pasted once, at the end), GPU inference, other local models.

Local models and real-time transcription moved into scope on 2026-12-05 (user request):
see milestone 1b.

## Roadmap

### Milestone 1 — Linux (KDE Plasma, Wayland first)

1. Config, recorder, transcription client, controller, command channel, with unit tests.
2. Clipboard and paste for Wayland (portal) and X11.
3. Neutralino tray and settings window.
4. `stt install` / `stt uninstall`: desktop entries and the systemd user service.
5. GUI check on a private display; user end-to-end test with a real endpoint.

Done when: the user binds a shortcut on KDE, dictates twice into two different apps,
and the text appears in both and on the clipboard; errors show as notifications.

### Milestone 1b — Real-time and local recognition (Linux) — approved 2026-12-05

Goal: four ways to recognize speech, chosen in Settings with one source choice and one
check box. In both real-time ways the status window shows the words as they are
recognized instead of the level meter. The final text is pasted once, at the end.

| Source | "Real-time model" off | "Real-time model" on |
| --- | --- | --- |
| Remote server | today: WAV → `POST /audio/transcriptions` | audio streamed over `wss://…/realtime?model=<model>` |
| Local model | whole recording → offline recognizer | audio fed while speaking → streaming recognizer |

Reference code (inspiration only): `dictation4me/realtime.py` (remote real-time
protocol) and `dictation4me_lite/asr.py`, `models.py`, `ui/overlay.py` (local engine,
model verification, live text).

**Settings (schema 2, migrated from 1: `source = remote`, `realtime = false`).**
Same form plus: a "Source" choice (Remote server / Local model) and a "Real-time model"
check box under the model field. With Local model, the URL, key and model fields are
hidden and a model panel shows: state (not downloaded, downloading n % with Cancel,
verifying, ready, failed + reason), "Download model (642 MB, needs 2.1 GB free)",
"Remove model". Language stays one field; the local model knows `en` and `cs`, other
codes fall back to automatic detection with a hint under the field.

**Remote real-time** (protocol as in dictation4me, verified there against vLLM via
LiteLLM): URL from the base URL (`http→ws`, `https→wss`, path `+/realtime`,
`?model=`); `Authorization: Bearer`. Expect `session.created`; send `session.update`
with the model and, for non-transcription sessions, an initial
`input_audio_buffer.commit`; stream `input_audio_buffer.append` (base64 PCM16 16 kHz
mono, 100 ms blocks); end with `input_audio_buffer.commit {final: true}`; text from
`transcription.delta` / `transcription.done` (and the OpenAI `conversation.item.
input_audio_transcription.*` names). Library: `websockets` (sync client in a worker
thread). Limits: connect 8 s, final text 30 s after stop, send queue 60 s of audio
(overflow is an error, never silent drop). On any real-time failure the error is
reported and nothing is pasted (decision D1).

**Local model.** The package is pinned in a bundled manifest (copied from
`bigbatmanorg/stt-models`, tag `model-nemotron-r1`): URL, archive size and SHA-256,
and size + SHA-256 of each of the 8 files. Download with `urllib` into
`<data dir>/models/<id>.tar.zst.part`, resumable (HTTP Range), progress and cancel;
verify the archive hash; decompress with `zstandard` (window up to 1 GiB, as the
package needs), read the tar as a stream, accept only the listed regular files with
the listed sizes and hashes (no links, paths outside, extras), write into a private
staging directory, then rename into place and delete the archive. Interrupted or
failed installs leave no half model (staging removed at next start). Disk: 642 MB
download + 1.4 GB installed, never more than both at once.
Engine: `sherpa-onnx` 2.0.3 on CPU, one inference thread. Offline: `OfflineRecognizer.
from_transducer(model_type="nemo_transducer")` on the whole recording. Streaming:
`OnlineRecognizer.from_transducer` with the streaming encoder, fed in 20 ms frames,
text from `get_result_all`, at stop `input_finished()` and drain. Only the encoder
the current setting needs is loaded, at service start (background) and after a
settings change; it stays in memory (size measured in task 0).

**Recorder.** Adds a block feed for real-time: the PortAudio callback only queues the
block; a feeder thread converts to 16 kHz mono when the device gave another format and
hands it to the engine.

**Status window.** Real-time: two lines, the last words recognized (older text cut at
the left), the dot and timer as today; "Listening…" with the meter until the first
words arrive. The window grows to fit two lines. Non-real-time: unchanged.

**Test connection** works for all four: remote batch as today; remote real-time sends
1 s of silence through the socket; local loads the model and decodes 1 s of silence.

New runtime dependencies: `sherpa-onnx` (+ `sherpa-onnx-core`, 11 MB), `numpy`
(16 MB), `zstandard` (6 MB), `websockets` (0.2 MB); all have Linux and Windows wheels
for Python 3.11–3.14 (numpy ≥ 2.3 needs 3.12; uv picks a matching one).

Tasks:

0. Phase zero (pass/fail, before anything else): (a) download the release asset,
   verify it, unpack with `zstandard`, load both recognizers with sherpa-onnx 2.0.3 on
   Python 3.14, decode a speech clip; record load time, memory and speed of both.
   (b) One real-time session against the lab gateway's `asr-realtime` with a speech
   clip (needs your permission, decision D3). Save trimmed message transcripts as test
   fixtures (no key, no host).
1. Config schema 2 with migration; settings form (source, check box, model panel).
2. Model manager: manifest, download (resume, progress, cancel), verify, install,
   remove; tests with a small fake package and a local HTTP server.
3. Recorder block feed; engines: local offline, local streaming, remote real-time
   (tests: fake sherpa module, fake WebSocket server replaying the fixtures).
4. Controller: real-time sessions, live text events, failure handling (D1).
5. Status window live text.
6. GUI check (private KWin, 96 and 144 dpi): every settings state, download progress
   and failure, live text; integration test with the real local model (marked slow).
7. User end-to-end test of all four on the desktop.

Done when: on KDE the user dictates with each of the four settings into two apps; in
both real-time ways the words appear in the status window while speaking; the model
downloads from Settings with progress, survives a cancel and a restart, and a
corrupted download is refused; errors show as notifications.

Decisions (user, 2026-12-05):

- D1. Real-time fails mid-session (server gone, timeout, stalled): **report the error
  only**; that recording's text is lost (no fallback to batch).
- D2. Settings layout as above (Source choice + one shared "Real-time model" box).
- D3. Phase zero (b) uses the lab gateway's `asr-realtime` with the key from the
  project's private place; nothing about it is committed.
- D4. The four new dependencies are always installed (no optional extra).
- D5 (after phase zero). Stock sherpa-onnx 2.0.3 cannot run this model ("Missing Input:
  prompt_index", offline and streaming). Runtime: our own patched CPU wheel (upstream
  v2.0.3 + PR #4141 + an offline language-prompt patch, recipe in
  `packaging/sherpa-onnx/`), published in `bigbatmanorg/stt-models` and pinned by URL and
  SHA-256; STT is pinned to Python 3.14 (one wheel).

Changes made during implementation (with reasons):

- The status window does not grow: resizing needs the `window.setSize` route, a
  permission widening. Real-time modes open a taller window (440×100 design size,
  status row + two lines, bottom-aligned so the newest words stay visible); a mode
  change replaces the window after the dictation (`Window.close()` needs no route).
- Local streaming decodes every 100 ms of audio (not every 20 ms frame): same text,
  less per-call overhead. The recognizer uses up to 4 ONNX Runtime threads.
- Download states shown: not downloaded, downloading / checking / installing n % with
  Cancel, partial (resume), installed, failed + reason. Cancel keeps the partial file.
- Language codes other than `en`/`cs` use the model's automatic mode; the hint says the
  local model knows English and Czech only.
- Dependencies: `sherpa-onnx-core` is not needed (the own wheel carries its libraries).
  The wheel is Linux x86_64, CPython 3.14; Milestone 2 needs a Windows build.

### Milestone 1c — Linux release 0.1.0 — approved 2026-12-05

Goal: the public repository and three ways to install on Linux x86_64. No CI.

1. Repository: MIT licence; no email in project files; history replaced by one commit
   authored with the GitHub noreply address (user decision; nothing else private was
   found in the old history); then public.
2. App ID `io.github.bigbatmanorg.stt` (was the placeholder `org.example.stt`): on start
   the old config, data, cache and state folders are renamed to the new ones when the
   new ones do not exist; `stt install` removes the old desktop entries. The desktop's
   shortcut binding belongs to the app ID: press "Set up shortcut" once again.
3. ID, name and version live in `stt/__init__.py` (a wheel has no `app.toml`); a test
   keeps `app.toml` and `pyproject.toml` equal to them.
4. The window runtime: `stt install` and start-up install the pinned runtime into the
   per-user cache when it is missing (needed by `uv tool install`); the bundle carries it.
5. Bundle `stt-<version>-linux-x86_64.tar.gz` (`packaging/bundle.sh`): uv's standalone
   CPython 3.14 (the toolkit's managed installer needs the system's CPython 3.14, which
   Debian 13 and Ubuntu 24.04 do not have), the locked dependencies, the runtime and an
   `stt` launcher. Extract anywhere, run `./stt install`.
6. `install.sh` (curl | sh): installs missing system packages (apt, dnf, zypper, pacman;
   asks before sudo), downloads the bundle of the latest release, checks its SHA-256,
   extracts it to `~/.local/share/stt`, runs `stt install`.
7. `uv tool install git+https://github.com/bigbatmanorg/STT@v<version>`, then `stt install`.
8. GitHub release `v<version>` with the bundle and `SHA256SUMS`.

Done when: each of the three ways installs on the Linux lab VM (Debian 13, private HOME,
no system Python 3.14), starts, opens Settings and runs Test with the local model, and
uninstalls; the user's own installation keeps its settings and model after the ID change.

### Milestone 2 — Windows

1. Named-pipe command channel and instance lock (code paths exist, untested).
2. Global hotkey in the service, Win32 clipboard and `SendInput` paste.
3. Startup entry (`stt install`).
4. Lab test on Windows.

Done when: the same end-to-end test passes on Windows 11.

Work on branch `windows` (user decision 2026-12-05: nothing on `master` until finished).
Changes made during implementation (with reasons):

- Start at sign-in is a `HKCU\…\Run` value, not a Startup-folder file: no COM, no admin,
  listed in Task Manager > Startup apps. `stt install` also writes a Start-menu shortcut.
  Both run `pythonw.exe -m stt` (no console window); without a console the log goes to
  `<log dir>\stt.log` and errors outside the service show in a message box.
- Shortcut: Ctrl+Alt+D by default, changeable in Settings > Shortcut (user request
  2026-12-05). Stored as `hotkey` in the settings file without a schema change (older
  versions ignore it). New keys are registered before they are saved; when Windows refuses
  them, the old keys stay.
- Local model on Windows: `%LOCALAPPDATA%\<id>\models` (the data folder roams).
- Runtime: own Windows build of the same patched sherpa-onnx (`build_wheel.ps1`),
  release `runtime-sherpa-onnx-2.0.3-win-p1`, pinned by URL and SHA-256.

## 2026-12-14 — Tk user interface (branch `tk`; replaces Neutralino)

User decision: the app was over-engineered and unreliable (lag, hangs, wrong microphone);
keep all four recognition modes and the tray icon, make the windows plain Python Tk/ttk,
Linux first. What this changes in the sections above:

1. No window runtime: `neutralino-python`, `app.toml`, the `app.py` entry script,
   `requirements.in/.txt`, the managed build and the WebKitGTK / AppIndicator system
   libraries are gone. ID, name and version live in `stt/__init__.py` (+ version in
   `pyproject.toml`). The bundle is Python (with Tcl/Tk) + wheels + launcher.
2. One process, one Tk main loop. Other threads reach the windows only through
   `Service.ui` (a queue emptied every 20 ms).
3. Microphone: a setting (`Config.microphone`, '' = system default). With PipeWire or
   PulseAudio the audio comes from `parec`; a chosen microphone that is not connected is an
   error, never a silent fall-back to another one. Cause of the old fault: PortAudio saw
   only raw ALSA cards and always recorded from the first one, whatever the desktop's
   default was, and could not see Bluetooth microphones.
4. Status window: never takes focus (override-redirect), so it need not hide before the
   paste; one window resized per dictation for the real-time layout.
5. Tray: our own StatusNotifierItem + DBusMenu with the icon sent as pixels; left click
   opens Settings. Notifications through `org.freedesktop.Notifications`.
6. Light or dark follows the desktop (settings portal, read at start).
7. Windows (done 2026-12-14): same windows, drawn at the display's scale; tray icon, menu
   and notifications through `Shell_NotifyIcon`; light or dark from the Windows colour
   setting.
8. Installers (2026-12-14, user decision): `install.sh` and `install.ps1` install the system
   packages (Linux), uv, the release's wheel as a uv tool, and run `stt install`. This
   replaces the release bundles of Milestone 1c.
