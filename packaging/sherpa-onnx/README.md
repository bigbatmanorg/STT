# Patched sherpa-onnx wheel for the local model

STT's local model (NVIDIA Nemotron Labs Unified ASR 0.6B, our INT8 export, release
`model-nemotron-r1` in `bigbatmanorg/stt-models`) does not run on the PyPI
`sherpa-onnx` 2.0.3: offline and streaming decoding fail with
`Missing Input: prompt_index`. STT uses its own build instead.

| | |
| --- | --- |
| Source | `k2-fsa/sherpa-onnx` v2.0.3, commit `38016c6e0622e90bf417c35e8b47e0eb805af417` (Apache-2.0) |
| Patch 0001 | cherry-pick of upstream PR #4141 head `da171455`: language prompt and buffered streaming for Nemotron Labs Unified ASR (not merged upstream as of 2026-12-05) |
| Patch 0002 | language prompt for the offline NeMo transducer path |
| Build | CPU only, Release, `-ffile-prefix-map` (no build paths in the binaries); GPU, tests, websocket server and binaries off |
| Output | `sherpa_onnx-2.0.3-cp314-cp314-manylinux_2_39_x86_64.whl`: CPython 3.14, Linux x86_64, glibc ≥ 2.39 (tag from `auditwheel show`, applied by `retag_wheel.sh`; ONNX Runtime is inside the package) |
| Published | release `runtime-sherpa-onnx-2.0.3-p2` in `bigbatmanorg/stt-models`, SHA-256 `717da528a11b868fd39d32049e31d7291f9523182ee712f96d66a3c5cb3b4c74`. Releases are never replaced; a new build gets the next `-pN` |
| History | `-p1`: the same binaries tagged `linux_x86_64`, which managed neutralino builds refuse; superseded by `-p2` |

Windows x64 (2026-12-05, `build_wheel.ps1`): same source and patches, MSVC 14.44 (VS 2022
Build Tools), `/d1trimfile` instead of `-ffile-prefix-map`, built in `C:\sb`. Output
`sherpa_onnx-2.0.3-cp314-cp314-win_amd64.whl`, 11,477,147 bytes, SHA-256
`95143d5350781d409783c361b0bb37ed6aef888ea4d9a986c4e05b5b30cf7ec9`. **Not published yet**:
`pyproject.toml` points at a local copy in `.work/wheels/` until it is released next to the
Linux wheel. Verified on Windows 11 (i5-1245U): English clip recognized word for word in both
modes; 8.2 s first call including load, 1.4 s warm.

Build:

```bash
SHERPA_BUILD_DIR=/some/neutral/dir packaging/sherpa-onnx/build_wheel.sh 3.14
```

It needs network (git clone; the upstream CMake downloads its pinned ONNX Runtime),
gcc/g++ and uv, and prints the wheel's SHA-256. `SHERPA_BUILD_DIR` defaults to
`.work/sherpa-onnx`; for a published build use a path without personal names (it is
written into the wheel's `sherpa-onnx.pc`).

Verified (2026-12-05, i7-10875H, 4 threads): offline real-time factor 0.13–0.21 on
English and Czech clips; streaming paced in real time gives the first words after
1.8–2.9 s and the final text 0.3–0.6 s after the end; load 1.4–3 s, about 1 GB RSS per
recognizer.
