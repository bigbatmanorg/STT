#!/usr/bin/env bash
# Give a locally built linux_x86_64 wheel the manylinux tag auditwheel finds it consistent
# with (ONNX Runtime is already inside the package, nothing needs grafting). Managed
# neutralino builds accept only manylinux tags.
#
#   packaging/sherpa-onnx/retag_wheel.sh <wheel>   -> manylinux_2_NN wheel next to it + SHA-256
set -euo pipefail
wheel=$1
tools=(uv run --no-project --with auditwheel==6.6.0 --with patchelf==0.17.2.4 --with wheel==0.45.1)
report=$("${tools[@]}" auditwheel show "$wheel" 2>&1)
# First quoted tag: 'is consistent with the following platform tag: "manylinux_2_NN_x86_64"'.
tag=$(tr '\n' ' ' <<<"$report" | grep -o 'consistent with the following platform tag: "manylinux_[0-9_]*x86_64"' \
  | grep -o 'manylinux_[0-9_]*x86_64' | head -1)
[ -n "$tag" ] || { echo "auditwheel found no manylinux tag:" >&2; echo "$report" >&2; exit 1; }
# Libraries outside the package must be ones the manylinux policy allows (auditwheel lists
# only the system ones here); a graft need would show up as an error in "repair".
"${tools[@]}" python -m wheel tags --remove --platform-tag "$tag" "$wheel" >/dev/null
out="$(dirname "$wheel")/$(basename "$wheel" | sed "s/linux_x86_64/$tag/")"
echo "tag: $tag"
sha256sum "$out"
