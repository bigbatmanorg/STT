# STT — agent instructions

Desktop app built with [neutralino-python](https://pypi.org/project/neutralino-python/):
a Python UI (`neutralino.ui`) on the stock Neutralinojs runtime. No Node.js.

## Layout

- `stt/app.py` — service (tray, settings window), CLI `main()`. All app code lives in `stt/`.
- `stt/controller.py` — idle → recording → transcribing state machine (no UI, no I/O).
- `stt/overlay.py` — status window (recording / transcribing): level meter, live words.
- `stt/engines.py` — the four modes (remote/local × normal/real-time), model download job.
  `stt/realtime.py` (WebSocket client, shared `LiveSession`), `stt/local.py` (sherpa-onnx),
  `stt/models.py` + `stt/model_manifest.json` (pinned model package: download, verify, install).
- `packaging/sherpa-onnx/` — recipe of our patched sherpa-onnx wheel (see its README).
- `stt/recorder.py` (sounddevice), `stt/transcribe.py` (urllib), `stt/config.py`,
  `stt/ipc.py` (command socket, instance lock), `stt/desktop.py` + `stt/portal.py`
  (clipboard, paste), `stt/install.py` (desktop entries, systemd user unit).
- `specs/SPEC.md` — specification and roadmap. `reports/PROGRESS.md` — status.
- `app.py` — 2-line entry shim that calls `stt.app.main()`. Neutralino's `run`/`build`
  need an entry *script* and ship only modules next to it, so keep it and keep the
  flat layout (no `src/`).
- `app.toml` — neutralino app metadata (id, name, version, entry, package).
  Unknown keys are errors.
- `pyproject.toml` — uv project; console script `stt = "stt.app:main"`.

## Commands

```bash
uv sync                                   # install / update the venv
uv run stt                                # run the app
uv run neutralino run --watch             # run with restart on change
uv run neutralino doctor                  # check runtime and environment
uv run neutralino build                   # portable build in dist/stt
packaging/requirements.sh --wheelhouse .work/wheelhouse   # requirements.txt + all wheels
uv run neutralino build --mode managed --wheelhouse .work/wheelhouse   # installer
uv run pytest                             # tests (needs dbus-daemon for test_portal.py)
packaging/bundle.sh                       # release bundle: dist/stt-linux-x86_64.tar.gz + SHA256SUMS
powershell -File packaging\bundle_windows.ps1   # Windows: dist\stt-windows-x86_64.zip, line added to
                                          # SHA256SUMS (bundle.sh rewrites that file: build Linux first)
STT_TEST_MODEL_ROOT=<models dir> STT_TEST_CLIP=<speech.wav> uv run pytest tests/test_local.py  # real model
uv run ruff format stt tests app.py && uv run ruff check stt tests app.py
```

After changing dependencies, run `packaging/requirements.sh` (managed builds need exact pins
with hashes, no markers or URLs; sherpa-onnx is not on PyPI, hence the wheelhouse).

## Skills

Neutralino ships agent skills. They are exported to `.agents/skills/` (one copy);
`.claude/skills` is a symlink to it. Read the matching `SKILL.md` before you work in
that area:

| Skill | Use for |
| --- | --- |
| `neutralino-python` | Start here: modes, CLI, architecture |
| `neutralino-ui` | Python-defined windows: components, state, forms, themes, profiles |
| `neutralino-app-patterns` | Tables, CRUD, dashboards, background jobs, settings |
| `neutralino-native` | Files, windows, dialogs, clipboard; allow lists and profiles |
| `neutralino-rpc` | `app.expose`, progress, cancellation, streams, extensions |
| `neutralino-frontend` | HTML/JS or React/Vue/Svelte frontends, custom components |
| `neutralino-packaging` | `app.toml`, portable and managed builds, install/uninstall |
| `neutralino-updates` | Self-updates and release assets |

After upgrading `neutralino-python`, refresh the skills:

```bash
uv run neutralino skills export .agents/skills --force \
  --skill neutralino-python --skill neutralino-ui --skill neutralino-app-patterns \
  --skill neutralino-native --skill neutralino-rpc --skill neutralino-frontend \
  --skill neutralino-packaging --skill neutralino-updates
```

Check `uv run neutralino skills list` for new skills. `neutralino-maintenance` is left
out on purpose: it is for maintaining the toolkit itself.

## Rules for this project

- ID, name and version are in `stt/__init__.py`, `app.toml` and (version) `pyproject.toml`:
  change them together (`tests/test_metadata.py` checks).
- `requires-python` (`>=3.14,<3.15`: our sherpa-onnx wheel is cp314) matches `[package].python`
  in `app.toml`; change both together.
- The UI uses `profile="custom"`: `restricted` plus exactly `os.setTray`,
  `os.showNotification`, `window.show`, `window.hide`, `window.focus` (`ROUTES` in
  `stt/app.py`). Any further widening is a security decision for the user.
- GUI checks on a private Xvfb display: unset `WAYLAND_DISPLAY` and set
  `GDK_BACKEND=x11`, or the window opens on the user's desktop.
- `AGENTS.md` and `CLAUDE.md` are excluded from builds in `app.toml`. `.agents/` and
  `.claude/` are hidden folders, which builds skip anyway.

## Decisions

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
