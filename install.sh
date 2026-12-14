#!/bin/sh
# Install or update STT on Linux x86_64 (no root except for missing system packages):
#
#   curl -fsSL https://raw.githubusercontent.com/bigbatmanorg/STT/master/install.sh | sh
#
# 1. system packages (Debian/Ubuntu: apt-get through sudo; elsewhere: says what is missing)
# 2. uv, when it is not installed yet
# 3. STT with its own Python, as a uv tool
# 4. menu entries and the background service, started now
#
# Remove: stt uninstall && uv tool uninstall stt
# STT_PACKAGE installs another wheel (a file or a URL; testing).
set -eu

VERSION=0.3.0
PACKAGE=${STT_PACKAGE:-https://github.com/bigbatmanorg/STT/releases/download/v$VERSION/stt-$VERSION-py3-none-any.whl}

say() { printf '%s\n' "$*"; }
die() { printf 'STT install: %s\n' "$*" >&2; exit 1; }

[ "$(uname -sm)" = "Linux x86_64" ] || die "this installer needs Linux on x86_64 (Windows: install.ps1)."

# 1. System packages
missing=""
for pair in pactl:pulseaudio-utils parec:pulseaudio-utils xrdb:x11-xserver-utils \
  xrandr:x11-xserver-utils wl-copy:wl-clipboard xclip:xclip xdotool:xdotool; do
  command -v "${pair%%:*}" >/dev/null 2>&1 && continue
  case " $missing " in *" ${pair#*:} "*) ;; *) missing="$missing ${pair#*:}" ;; esac
done
if [ -n "$missing" ]; then
  if command -v apt-get >/dev/null 2>&1; then
    say "Installing system packages:$missing"
    sudo=""
    [ "$(id -u)" -eq 0 ] || sudo=sudo
    $sudo apt-get install -y $missing </dev/null || die "run this, then try again: sudo apt-get install$missing"
  else
    say "Install these with your package manager (Debian names; STT needs them to record and paste):$missing"
  fi
fi

# 2. uv
PATH=$PATH:$HOME/.local/bin
if ! command -v uv >/dev/null 2>&1; then
  say "Installing uv"
  curl -LsSf https://astral.sh/uv/install.sh | sh || die "uv could not be installed; see https://docs.astral.sh/uv/"
  command -v uv >/dev/null 2>&1 || die "uv was installed but not found; open a new terminal and try again."
fi

# 3. STT (--force replaces the "stt" command of releases up to 0.2.0)
uv tool install --force --python 3.14 "$PACKAGE"

# 4. Menu entries and service
"$(uv tool dir --bin)/stt" install
rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}"/stt/stt-*-linux-x86_64 # bundles of releases up to 0.2.0
say "STT is installed and running (tray icon). Open Settings from the menu or with: stt settings"
