#!/bin/sh
# Install or update STT on Linux x86_64:
#
#   curl -fsSL https://raw.githubusercontent.com/bigbatmanorg/STT/master/install.sh | sh
#
# 1. checks the machine (x86_64, glibc 2.39+, systemd user session);
# 2. on Debian/Ubuntu installs the missing system libraries with apt (asks before sudo);
#    elsewhere lists what to install;
# 3. downloads the latest release bundle, checks its SHA-256, unpacks it into
#    ~/.local/share/stt/ and links ~/.local/bin/stt;
# 4. runs "stt install": menu entries and the background service, started now.
#
# STT_RELEASE_URL overrides the download folder (testing). Remove: stt uninstall, then
# rm -rf ~/.local/share/stt ~/.local/bin/stt
set -eu

REPO_URL=https://github.com/bigbatmanorg/STT
BASE=${STT_RELEASE_URL:-$REPO_URL/releases/latest/download}
DEST=${XDG_DATA_HOME:-$HOME/.local/share}/stt
BIN=$HOME/.local/bin
ASSET=stt-linux-x86_64.tar.gz
DEBIAN_PACKAGES="libportaudio2 libwebkit2gtk-4.1-0 libayatana-appindicator3-1 wl-clipboard xclip xdotool"

say() { printf '%s\n' "$*"; }
die() { printf 'STT install: %s\n' "$*" >&2; exit 1; }

# 1. Machine
[ "$(uname -s)" = Linux ] || die "This installer is for Linux; on Windows use install.ps1 (see the README)."
[ "$(uname -m)" = x86_64 ] || die "STT needs an x86_64 machine; this one is $(uname -m)."
glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null | awk '{print $2}')
[ -n "$glibc" ] || die "glibc was not found; STT needs glibc 2.39 or newer."
major=${glibc%%.*}; minor=${glibc#*.}; minor=${minor%%.*}
if [ "$major" -lt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -lt 39 ]; }; then
  die "STT needs glibc 2.39 or newer (Ubuntu 24.04, Debian 13, Fedora 40 or later); this system has $glibc."
fi
for tool in curl tar sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || die "'$tool' is needed; install it and run this again."
done

# 2. System libraries
if command -v dpkg-query >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
  missing=""
  for p in $DEBIAN_PACKAGES; do
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "ok installed" || missing="$missing $p"
  done
  if [ -n "$missing" ]; then
    say "STT needs these system packages:$missing"
    if [ "$(id -u)" -eq 0 ]; then
      apt-get install -y $missing
    elif (exec </dev/tty) 2>/dev/null; then
      printf 'Install them now with "sudo apt-get install%s"? [Y/n] ' "$missing"
      read -r answer </dev/tty || answer=n
      case $answer in
        ""|y|Y|yes|Yes) sudo apt-get install -y $missing </dev/tty ;;
        *) die "not installed; install them and run this again." ;;
      esac
    else
      die "no terminal to ask; run: sudo apt-get install$missing"
    fi
  fi
else
  say "Not a Debian/Ubuntu system: make sure these are installed (names differ per distribution):"
  say "  PortAudio, WebKitGTK 4.1, Ayatana AppIndicator (GTK 3), wl-clipboard, xclip, xdotool"
fi

# 3. Download, check, unpack
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT INT TERM
say "Downloading $BASE/$ASSET"
curl -fL --progress-bar -o "$tmp/$ASSET" "$BASE/$ASSET" || die "download failed: $BASE/$ASSET"
curl -fsSL -o "$tmp/SHA256SUMS" "$BASE/SHA256SUMS" || die "download failed: $BASE/SHA256SUMS"
(cd "$tmp" && grep " $ASSET\$" SHA256SUMS | sha256sum -c --quiet -) \
  || die "the download does not match its SHA-256 checksum; try again later."
mkdir -p "$DEST" "$BIN"
tar -C "$tmp" -xzf "$tmp/$ASSET"
name=$(cd "$tmp" && ls -d stt-*-linux-x86_64 2>/dev/null | head -1)
[ -n "$name" ] && [ -x "$tmp/$name/stt" ] || die "the bundle has an unexpected layout."
rm -rf "${DEST:?}/$name.new"
mv "$tmp/$name" "$DEST/$name.new"
rm -rf "${DEST:?}/$name"
mv "$DEST/$name.new" "$DEST/$name"
ln -sfn "$DEST/$name/stt" "$BIN/stt"

# 4. Register and start; then drop older versions (the service now runs the new one)
"$DEST/$name/stt" install
for old in "$DEST"/stt-*-linux-x86_64; do
  [ "$old" = "$DEST/$name" ] || rm -rf "$old"
done
say ""
say "STT $(echo "$name" | sed 's/^stt-//; s/-linux-x86_64$//') is installed and running (tray icon)."
say "Open Settings from the menu or with: stt settings"
case ":$PATH:" in *":$BIN:"*) ;; *) say "Note: $BIN is not on your PATH; the menu entry works anyway." ;; esac
