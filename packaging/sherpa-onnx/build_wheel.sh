#!/usr/bin/env bash
# Build the patched CPU-only sherpa-onnx wheel STT needs for the local Nemotron model.
#
#   packaging/sherpa-onnx/build_wheel.sh [python-version]   (default 3.14)
#   -> .work/sherpa-onnx/wheels/sherpa_onnx-2.0.3-cp314-cp314-linux_x86_64.whl
#
# Why: stock sherpa-onnx 2.0.3 (PyPI) fails on this model with "Missing Input:
# prompt_index" (offline and streaming). Source: k2-fsa/sherpa-onnx v2.0.3
# (38016c6e) + two patches:
#   0001 cherry-pick of upstream PR #4141 head da171455 (language prompt, buffered
#        streaming for Nemotron Labs Unified ASR; not merged upstream as of 2026-12-05)
#   0002 language prompt for the offline NeMo transducer path
# ONNX Runtime's prebuilt library is fetched by the upstream CMake (pinned SHA-256).
# Needs network (git clone, ORT download), gcc/g++, uv. GPU is off. TTS and speaker
# diarization stay on: the Python package imports their symbols unconditionally.
set -euo pipefail
PY=${1:-3.14}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
# SHERPA_BUILD_DIR: build elsewhere (release builds: a neutral path, it ends up in the .pc file).
WORK=${SHERPA_BUILD_DIR:-$ROOT/.work/sherpa-onnx}
SRC=$WORK/src
ENV=$WORK/env-$PY
OUT=$WORK/wheels
rm -rf "$SRC"
mkdir -p "$WORK" "$OUT"
git clone --quiet https://github.com/k2-fsa/sherpa-onnx "$SRC"
git -C "$SRC" checkout --quiet 38016c6e0622e90bf417c35e8b47e0eb805af417
git -C "$SRC" -c user.name=build -c user.email=build@localhost am --quiet "$ROOT"/packaging/sherpa-onnx/patches/*.patch
[ -x "$ENV/bin/python" ] || uv venv -q -p "$PY" "$ENV"
uv pip install -q -p "$ENV/bin/python" setuptools==80.9.0 wheel==0.45.1 cmake==3.31.6 pybind11==3.0.1 numpy pip
(cd "$SRC" && PATH="$ENV/bin:$PATH" \
  SHERPA_ONNX_CMAKE_ARGS="-DCMAKE_BUILD_TYPE=Release -DSHERPA_ONNX_ENABLE_GPU=OFF -DSHERPA_ONNX_ENABLE_TESTS=OFF -DSHERPA_ONNX_ENABLE_WEBSOCKET=OFF -DSHERPA_ONNX_ENABLE_BINARY=OFF -DCMAKE_C_FLAGS=-ffile-prefix-map=$WORK=/build -DCMAKE_CXX_FLAGS=-ffile-prefix-map=$WORK=/build" \
  SHERPA_ONNX_MAKE_ARGS=-j"$(nproc)" "$ENV/bin/python" -m pip wheel --no-build-isolation --no-deps -w "$OUT" .)
"$ROOT"/packaging/sherpa-onnx/retag_wheel.sh "$OUT"/sherpa_onnx-2.0.3-*-linux_x86_64.whl
