# STT

Push-to-talk dictation. Press a shortcut, speak, press it again: the speech is recognized
and the text is copied to the clipboard and pasted into the focused input.

Four ways to recognize, chosen in Settings:

| Source | Normal | "Real-time model" checked |
| --- | --- | --- |
| Remote server | recording sent to an OpenAI-compatible `/audio/transcriptions` | audio streamed to the server's `/realtime` WebSocket while you speak |
| Local model | whole recording recognized on this computer | recognized while you speak |

In both real-time ways the status window shows the words as they are recognized; the text
is pasted once, at the end. The local model (NVIDIA Nemotron Labs Unified ASR 0.6B,
English and Czech, CPU, licence OpenMDW-1.1) is downloaded from Settings: 0.64 GB
download, 1.4 GB on disk, about 1 GB of memory while loaded.

Linux (KDE Plasma, Wayland or X11) and Windows 10/11 x64. The windows are plain Tk: no
browser engine, about 60 MB of memory with a remote server (measured; the WebKit version peaked above 500 MB).

> Branch `tk`: the windows were rewritten from Neutralino/WebKit to Tk and verified on
> Linux only. On Windows the latest release (0.2.0, WebView2) is still the one to install;
> the Tk version there has no tray icon yet and is untested.

## Install (Linux)

Needs an x86_64 machine with glibc 2.39 or newer (Ubuntu 24.04, Debian 13, Fedora 40 or
later) and a desktop with a systemd user session (KDE Plasma is tested). Three ways; each
ends with STT running in the tray and its settings window open.

**1. One command** (Debian and Ubuntu install the system libraries for you; it asks
before using sudo):

```bash
curl -fsSL https://raw.githubusercontent.com/bigbatmanorg/STT/master/install.sh | sh
```

It downloads the latest release bundle, checks its SHA-256, unpacks it into
`~/.local/share/stt/`, links `~/.local/bin/stt` and runs `stt install`. Run it again to
update.

**2. Download the bundle**: `stt-linux-x86_64.tar.gz` from the
[latest release](https://github.com/bigbatmanorg/STT/releases/latest) (about 70 MB; it carries
its own Python). Unpack it where it should stay, then:

```bash
tar -xzf stt-linux-x86_64.tar.gz
stt-*-linux-x86_64/stt install
```

**3. uv tool** ([uv](https://docs.astral.sh/uv/) installs the Python 3.14 STT needs):

```bash
uv tool install git+https://github.com/bigbatmanorg/STT@v0.2.0
stt install
```

Update with
`uv tool install --force git+https://github.com/bigbatmanorg/STT@<new tag>` and
`stt install`.

With ways 2 and 3 install the system libraries yourself. Debian/Ubuntu:

```bash
sudo apt install pulseaudio-utils x11-xserver-utils wl-clipboard xclip xdotool
```

Other distributions: `pactl` and `parec` (PulseAudio tools; they also talk to PipeWire),
`xrdb` and `xrandr`, and `wl-clipboard` with XWayland (Wayland) or `xclip` and `xdotool`
(X11). Without a sound server STT records through PortAudio (`libportaudio2`). The tray
icon needs a StatusNotifierItem host: KDE Plasma has one, GNOME needs the AppIndicator
extension.

Uninstall: `stt uninstall` (service and menu entries), then delete the program:
`rm -rf ~/.local/share/stt ~/.local/bin/stt` (way 1), the unpacked folder (2) or
`uv tool uninstall stt` (3). Settings and the downloaded model stay in
`~/.config/io.github.bigbatmanorg.stt/` and `~/.local/share/io.github.bigbatmanorg.stt/`;
delete those too to remove everything.

The local speech runtime is our own build of sherpa-onnx
([packaging/sherpa-onnx](packaging/sherpa-onnx/README.md)), which is why STT needs
Python 3.14 and glibc 2.39.

## Install (Windows)

Windows 10 or 11, 64-bit, with the WebView2 runtime (part of Windows 11). No administrator
rights needed.

**1. One command** in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/bigbatmanorg/STT/master/install.ps1 | iex"
```

It downloads the latest release bundle, checks its SHA-256, unpacks it into
`%LOCALAPPDATA%\Programs\STT\` and runs `stt install`: a Start menu entry and start at
sign-in, started now. Run it again to update.

**2. Download the bundle**: `stt-windows-x86_64.zip` from the
[latest release](https://github.com/bigbatmanorg/STT/releases/latest) (about 48 MB, with its
own Python and window runtime). Unzip it where it should stay, then run `stt.cmd install`
in that folder. `stt.cmd uninstall` removes the Start menu entry and the start at sign-in.

**3. From source** with `uv` (fetches Python 3.14 and our Windows build of the speech
runtime): `git clone https://github.com/bigbatmanorg/STT`, then `uv sync`, `uv run stt`.

The shortcut is Ctrl+Alt+D; choose another one in Settings > Shortcut (keys Windows already
uses, such as Win+H, are taken over while STT runs). The model is stored
in `%LOCALAPPDATA%\io.github.bigbatmanorg.stt\models`, settings in
`%APPDATA%\io.github.bigbatmanorg.stt\config`, the log (when started without a console)
in `%LOCALAPPDATA%\io.github.bigbatmanorg.stt\log\stt.log`. Paste does not reach programs
running as administrator (a Windows rule); the text is still on the clipboard.

## Set up

The settings window opens on first start. The line at the top shows the state (green:
ready; yellow: not set up yet) and names the mode in use. On the **Recognition** tab choose **Remote server**
or **Local model**; only the chosen source's settings are shown. For a server, fill in the
API base URL (for example `https://api.openai.com/v1`), API key and model; for real-time,
check **Real-time** and enter the server's real-time model. For the local model, press
**Download model** (resumable; Cancel keeps what was downloaded). A changed source or
real-time choice takes effect only after **Save** (the window says so until then). Then
press **Test**: it runs the chosen mode on one second of silence.

On the **Microphone and shortcut** tab choose the microphone. **System default** follows
the microphone chosen in the desktop's sound settings; any other choice (USB, built-in,
Bluetooth) is used whatever the desktop's default is. If the chosen one is not connected,
dictation says so instead of recording from another microphone.

On the same tab press **Set up shortcut**. The desktop shows its own shortcut
dialog (suggested key: Ctrl+Alt+D); confirm or pick another key. This is needed once; the
desktop keeps the shortcut. Without a portal (some desktops), bind any shortcut to the
`stt toggle` command shown in Settings.

On Wayland the first paste asks for permission ("allow input control"). Allow it once;
later pastes do not ask again.

## Use

The icon is a microphone; in the tray its colour shows the state:

| Tray icon | Meaning |
| --- | --- |
| blue | ready |
| gray | microphone is opening: wait before speaking (about 0.5 s on some devices) |
| red | recording: speak |
| amber | transcribing |

Click the tray icon to open Settings; its menu starts and stops dictation and quits STT.

While recording and transcribing, a small window at the bottom of the main screen shows the
same state, with a live microphone level meter and a timer; in real-time modes it is a
little taller and shows the newest recognized words instead of the meter. If real-time
recognition fails during a dictation, the recording stops and the error is shown; nothing
is pasted. It never takes keyboard focus, so
the text goes to the window you were typing in. On Wayland STT's windows need XWayland.

Errors appear as desktop notifications and in the tray menu. If paste fails, the text is
still on the clipboard.

## Commands

```bash
stt                         # start the service (opens Settings if it already runs)
stt toggle                  # start / stop dictation
stt settings                # open the settings window
stt quit                    # stop the service
stt uninstall               # remove the service and desktop entries
```

Settings are in `~/.config/io.github.bigbatmanorg.stt/config.json` (mode 0600; the API key is stored
in plain text). Service log: `journalctl --user -u stt`.

## Development

```bash
uv sync
uv run stt install          # registers this checkout's venv as the service
uv run pytest
packaging/bundle.sh         # dist/stt-linux-x86_64.tar.gz + SHA256SUMS
```

## Licence

MIT ([LICENSE](LICENSE)). The local model is NVIDIA's, under OpenMDW-1.1; the bundle
includes CPython with Tcl/Tk (PSF and Tcl/Tk licences).
