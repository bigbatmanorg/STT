#!/usr/bin/env bash
# Build the Linux bundle: a folder with its own Python, every dependency and the window
# runtime, packed as dist/stt-linux-x86_64.tar.gz (+ SHA256SUMS). Extract anywhere and run
# ./stt install. Nothing in it needs the system's Python.
#
#   packaging/bundle.sh
#
# Why not `neutralino build --mode managed`: its installer builds a venv from the target
# machine's CPython 3.14, which Debian 13 and Ubuntu 24.04 do not have. Here the Python is
# uv's standalone CPython (python-build-standalone, relocatable).
# Needs uv and network on first run (Python, locked wheels, the runtime).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PYVER=3.14.10
cd "$ROOT"
VERSION=$(uv run --no-sync python -c "import stt; print(stt.VERSION)")
NAME=stt-$VERSION-linux-x86_64
WORK=$ROOT/.work/bundle
OUT=$ROOT/dist
rm -rf "$WORK"
mkdir -p "$WORK/$NAME" "$OUT"
B=$WORK/$NAME

# 1. Python: copy of uv's standalone build (no venv: a venv points back to its base).
uv python install -q "$PYVER"
# By folder name: `uv python find` inside the project returns the project's .venv.
PYHOME=$(uv python dir)/cpython-$PYVER-linux-x86_64-gnu
[ -x "$PYHOME/bin/python3.14" ] && [ ! -e "$PYHOME/pyvenv.cfg" ] || { echo "no standalone Python at $PYHOME" >&2; exit 1; }
cp -a "$PYHOME" "$B/python"
rm -f "$B"/python/lib/python3.14/EXTERNALLY-MANAGED
PY=$B/python/bin/python3.14

# 2. Dependencies exactly as locked (hashes checked), then STT itself.
uv export -q --frozen --no-dev --no-emit-project --format requirements-txt -o "$WORK/requirements.txt"
uv pip install -q --python "$PY" --require-hashes -r "$WORK/requirements.txt"
uv build -q --wheel -o "$WORK/wheel"
uv pip install -q --python "$PY" --no-deps "$WORK"/wheel/stt-"$VERSION"-*.whl
# Console scripts of the packages carry this build folder in their #! line; STT runs as
# `python -m stt`, so drop them.
grep -l "^#!$B/" "$B"/python/bin/* | xargs -r rm -f
# Bytecode records the folder it was compiled in (uv's cache, this machine's runs of the
# shared Python); Python recompiles on the user's machine.
# uv writes its install folder into the build configuration (used only to compile C
# extensions); put back python-build-standalone's neutral prefix. pip's record of the
# local wheel file is not needed either.
sed -i "s|$PYHOME|/install|g" "$B"/python/lib/python3.14/_sysconfigdata_*.py
rm -f "$B"/python/lib/python3.14/site-packages/stt-"$VERSION".dist-info/direct_url.json
# The same holds for the standard library (written while the shared Python ran here).
find "$B/python/lib" -name __pycache__ -type d -prune -exec rm -rf {} +

# 3. The pinned window runtime (installed and hash-checked by neutralino-python).
RT=$("$PY" -I -B -c "from neutralino import runtime; print(runtime.install().path)")
mkdir -p "$B/runtime"
cp "$RT" "$B/runtime/"
cp "$(dirname "$RT")/LICENSE.neutralinojs" "$B/runtime/"

# 4. Launcher, licence, short readme.
cat > "$B/stt" <<'EOF'
#!/bin/sh
# STT launcher: this folder's Python and window runtime. `stt install` registers this file.
here=$(dirname "$(readlink -f "$0")")
export NEUTRALINO_RUNTIME="$here/runtime/neutralino-linux_x64"
export STT_LAUNCHER="$here/stt"
exec "$here/python/bin/python3.14" -I -m stt "$@"
EOF
chmod 755 "$B/stt"
cp LICENSE "$B/"
cat > "$B/README.txt" <<EOF
STT $VERSION for Linux x86_64 (glibc 2.39 or newer). https://github.com/bigbatmanorg/STT

  ./stt install      menu entries + background service, started now
  ./stt uninstall    remove them (then delete this folder)

Keep this folder where it is after "install": the service runs from it.
Needs: libportaudio2, libwebkit2gtk-4.1-0, libayatana-appindicator3-1; Wayland: wl-clipboard;
X11: xclip and xdotool.
Bundled: CPython (PSF licence), Neutralinojs runtime (MIT, runtime/LICENSE.neutralinojs),
the Python packages in python/lib/python3.14/site-packages (each with its licence).
EOF

# 5. Self-contained check, then pack: no link may leave the folder, and the Python must be
# the folder's own (not a venv of a Python elsewhere).
bad=$(find "$B" -type l | while read -r l; do
  case $(readlink -f "$l") in "$B"/*) ;; *) echo "$l -> $(readlink "$l")" ;; esac
done)
[ -z "$bad" ] || { echo "links leaving the bundle:" >&2; echo "$bad" >&2; exit 1; }
[ ! -e "$B/python/pyvenv.cfg" ] || { echo "bundle Python is a venv" >&2; exit 1; }
# -B: write no bytecode now (it would record this build folder's path).
"$PY" -I -B -c "import sys; p = sys.argv[1]; assert sys.prefix == sys.base_prefix and sys.prefix.startswith(p), sys.prefix" "$B"
"$PY" -I -B -m stt --version
"$PY" -I -B -c "import sherpa_onnx, numpy, sounddevice, stt.app"
leaks=$(grep -rlaF -e "$B" -e "$HOME/" "$B" || true)
[ -z "$leaks" ] || { echo "files recording this machine's paths:" >&2; echo "$leaks" >&2; exit 1; }
tar -C "$WORK" --owner=0 --group=0 --numeric-owner -czf "$OUT/stt-linux-x86_64.tar.gz" "$NAME"
(cd "$OUT" && sha256sum stt-linux-x86_64.tar.gz > SHA256SUMS)
du -h "$OUT/stt-linux-x86_64.tar.gz"
cat "$OUT/SHA256SUMS"
