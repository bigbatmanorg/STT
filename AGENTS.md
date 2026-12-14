# STT — agent instructions

Desktop app in plain Python: Tk/ttk windows, everything else on threads. No browser
engine, no Node.js. (Until 2026-12-14 the windows were Neutralino/WebKit.)

## Layout

- `stt/app.py` — service: wires everything, Tk main loop, CLI `main()`. Other threads reach
  the windows only through `Service.ui(fn)`.
- `stt/settings.py` (settings window), `stt/overlay.py` (status window: level meter, live
  words), `stt/theme.py` (ttk style, light/dark), `stt/tray.py` (tray icon as
  StatusNotifierItem + DBusMenu, notifications, the desktop's dark setting; Linux),
  `stt/tray_windows.py` (the same for Windows, ctypes).
- `stt/icon.py` — the microphone icon, drawn in code: tray (colour = state), windows, menu entry.
- `stt/controller.py` — idle → recording → transcribing state machine (no UI, no I/O).
- `stt/mics.py` — microphone list and capture backends (`parec` with PipeWire/PulseAudio,
  else PortAudio); `stt/recorder.py` — recording into memory, levels.
- `stt/engines.py` — the four modes (remote/local × normal/real-time), model download job.
  `stt/realtime.py` (WebSocket client, shared `LiveSession`), `stt/local.py` (sherpa-onnx),
  `stt/models.py` + `stt/model_manifest.json` (pinned model package: download, verify, install).
- `packaging/sherpa-onnx/` — recipe of our patched sherpa-onnx wheel (see its README).
- `stt/transcribe.py` (urllib), `stt/config.py`, `stt/paths.py` (per-user folders),
  `stt/ipc.py` (command socket, instance lock), `stt/desktop.py` + `stt/portal.py`
  (clipboard, paste), `stt/shortcut.py`, `stt/install.py` (desktop entries, systemd user unit).
- `specs/SPEC.md` — specification and roadmap. `reports/PROGRESS.md` — status.
- `pyproject.toml` — uv project; console script `stt = "stt.app:main"`. Flat layout (no `src/`).

## Commands

```bash
uv sync                                   # install / update the venv
uv run stt                                # run the app
uv run pytest                             # tests (need dbus-daemon for test_portal.py, test_tray.py)
packaging/bundle.sh                       # release bundle: dist/stt-linux-x86_64.tar.gz + SHA256SUMS
powershell -File packaging\bundle_windows.ps1   # Windows: dist\stt-windows-x86_64.zip
STT_TEST_MODEL_ROOT=<models dir> STT_TEST_CLIP=<speech.wav> uv run pytest tests/test_local.py  # real model
uv run ruff format stt tests && uv run ruff check stt tests
```

## Rules for this project

- Version is in `stt/__init__.py`, `pyproject.toml`, `install.sh` and `install.ps1`: change them together
  (`tests/test_metadata.py` checks).
- `requires-python` is `>=3.14,<3.15`: our sherpa-onnx wheel is cp314.
- Tk is not thread-safe: touch widgets only on the main thread; from any other thread use
  `Service.ui(fn)`.
- Sizes and fonts in the windows are pixels × `display_scale` (Xft.dpi / 96); never rely
  on Tk's own idea of the DPI.
- Tests must never show a window on the user's desktop: use the `tk_root` fixture
  (withdrawn root) and keep windows unmapped.
- GUI checks of the running app: a private headless KWin
  (`kwin_wayland --virtual --xwayland --exit-with-session <script>`), with its own
  `XDG_RUNTIME_DIR` / `XDG_CONFIG_HOME` so the running service is not reached, and
  `dbus-run-session` so the real tray and shortcut are not touched. Screenshot one window
  with `import -window <id>` (the root window is empty on XWayland).

## Decisions

- 2026-12-14: Windows rewritten from Neutralino/WebKit to Tk/ttk on branch `tk` (user
  decision: simpler, was laggy and hung; all four modes and the tray stay; Linux first).
  Own ttk style on "clam" (no theme dependency; scales with the display). Tray is our own
  StatusNotifierItem + DBusMenu on dbus-fast (Tk has none; no GTK needed).
- 2026-12-14: Audio through `parec` when PipeWire/PulseAudio runs. Measured on the user's
  machine: PortAudio listed only ALSA cards and its "default" was the first card (no
  pipewire-alsa plugin), so the desktop's microphone choice was ignored and Bluetooth was
  invisible. `parec --device=<unknown>` silently records from the default, so the source
  is checked against the list first.
- 2026-12-14: The status window is an override-redirect X window: KWin never focuses it
  (checked on a headless KWin), so the earlier "hide before paste" rule is not needed.
- 2026-12-14: Windows with Tk. Tray and notifications through `Shell_NotifyIcon`
  (`stt/tray_windows.py`). The process is system DPI aware: without it Windows enlarged a
  100 % picture (blurred at 150 %). Microphones: only PortAudio's DirectSound devices (one
  microphone was listed 11 times), and PortAudio is restarted before each use (~20 ms)
  because it reads the devices only once.
- 2026-12-14: Installers simplified (user decision): system packages, uv, `uv tool install`
  of the release's wheel, `stt install`. One wheel for both systems; no bundles in releases
  since 0.3.0 (`packaging/bundle*` still build them). Release = `uv build --wheel`, then
  `gh release create vX dist/stt-X-py3-none-any.whl dist/SHA256SUMS`; publish it together
  with the push, because the scripts on `master` name that version.
- 2026-12-14: Entries below about Neutralino (profile `custom`, `os.setTray`, runtime
  download, `app.toml`, managed builds, `display_scale` for WebKit) describe releases up
  to 0.2.0 and no longer apply on this branch.

- 2026-12-05: Milestone 2 (Windows) on branch `windows` until finished (user decision).
  Windows sherpa-onnx wheel: `packaging/sherpa-onnx/build_wheel.ps1`, release
  `runtime-sherpa-onnx-2.0.3-win-p1` (SHA-256 `95143d53…7ec9`), pinned by URL. Tests isolate the
  command pipe by `USERNAME` (`tests/conftest.py`): without it they reached a running STT.

- 2026-12-05: Flat layout with `app.py` shim, so one package serves `uv run stt` and
  `neutralino build`.
- 2026-12-05 (revised same day after user test): Shortcut via the XDG GlobalShortcuts
  portal, bound with one click in Settings (`stt/shortcut.py`); `stt toggle` stays as the
  fallback. Reason: binding a command in KDE settings was not one-click, and the entry did
  not appear until `kbuildsycoca6` ran (now done by `stt install`).
- 2026-12-05: Tray icons are written into the runtime's temp root and passed as
  `/icons/…`: the runtime prefixes the tray icon path with its app directory.
- 2026-12-05: Tests run their private `dbus-daemon` with a config without service
  directories; the default config auto-started the real portal, which outlived the tests.
- 2026-12-05: Paste on Wayland via the RemoteDesktop portal (code adapted from the old
  dictation4me-lite project); clipboard via `wl-copy`. X11 via `xclip`/`xsel` + `xdotool`.
- 2026-12-05: Profile widened from `restricted` to `custom` (five routes above) for the
  tray and notifications. Awaiting the user's confirmation.
- 2026-12-05: `os.setTray` crashes GTK if the window was never shown (runtime 6.11.0):
  the service shows the window, sets the tray, then hides it.
- 2026-12-05: The old reference project (outside this repo) is inspiration only; it
  does not define this architecture.
- 2026-12-05: Status window (`stt/overlay.py`) runs on XWayland (`GDK_BACKEND=x11` for
  all windows when `DISPLAY` exists on Wayland). Measured on a nested KWin: as a native
  Wayland window it appeared only on its first show; on XWayland it shows every time.
  It takes focus while shown; hiding returns focus in ~20 ms, so it is hidden before
  the paste (`DELIVERING`). `resizable: False` kept it 232 px tall: use min = max size.
- 2026-12-05: On X (XWayland) window sizes are multiplied by `Xft.dpi/96`
  (`display_scale`); WebKit zooms only text by it. The status window sizes everything
  in `vh`. Hidden-at-start X11 windows open at 200x200 unless min size is set.
- 2026-12-05: A requested stop exits 0 (`exit_status`), else systemd's
  `Restart=on-failure` restarts the service after Quit.
- 2026-12-05: Local model for a future on-device engine (not wired in yet) is hosted
  in the public repo `bigbatmanorg/stt-models`, release `model-nemotron-r1`:
  `https://github.com/bigbatmanorg/stt-models/releases/download/model-nemotron-r1/nemotron-unified-asr-0.6b-int8-023ce907-r1.tar.zst`,
  641,663,726 bytes, SHA-256
  `a0af333877c8763f4cefb69df00229584cd42fb7cabc7531549c43137e9e3d97`. It is our own
  sherpa-onnx INT8 export of `nvidia/nemotron-labs-unified-asr-0.6b` @ `023ce907`
  (NVIDIA ships only `.nemo`; no trusted ONNX export exists), offline + streaming
  encoders, OpenMDW-1.1. Compressed with `zstd -19 --long=30` (decoder needs
  `max_window_size=2**30`, ~1 GB RAM); per-file hashes are in its `model.json`. Releases
  are never replaced: a changed model gets a new `-rN` tag.
- 2026-12-05: Milestone 1b (real-time and local recognition; SPEC D1–D5). PyPI
  sherpa-onnx 2.0.3 cannot run that model ("Missing Input: prompt_index"): we pin our own
  patched build, release `runtime-sherpa-onnx-2.0.3-p2` in `bigbatmanorg/stt-models`
  (`manylinux_2_39_x86_64`, cp314, SHA-256 `717da528…4c74`); `-p1` is the same binaries
  with the `linux_x86_64` tag managed builds refuse. Python pinned to 3.14 (user decision).
- 2026-12-05: Real-time status window is a separate fixed size (no `window.setSize`
  route); changing the mode replaces the window after the dictation.
- 2026-12-05: Release 0.1.0 (Milestone 1c). Public repo, MIT. History replaced by one
  commit with the GitHub noreply address (user decision; the user ran the force-push);
  the repo's git config uses that address. App ID `io.github.bigbatmanorg.stt` (was
  `org.example.stt`; folders moved on start by `stt/legacy.py`). Three ways to install:
  `install.sh` (curl | sh), the release bundle (own standalone CPython 3.14: the managed
  neutralino installer needs a system 3.14, missing on Debian 13 / Ubuntu 24.04), `uv tool
  install git+…@vX`. Release = `packaging/bundle.sh` + `gh release create vX
  dist/stt-linux-x86_64.tar.gz dist/SHA256SUMS`; no CI.
