# Build the patched CPU-only sherpa-onnx wheel STT needs, on Windows x64 (MSVC).
#
#   powershell -File packaging\sherpa-onnx\build_wheel.ps1 [-Python 3.14] [-WorkDir C:\sb]
#   -> <WorkDir>\wheels\sherpa_onnx-2.0.3-cp314-cp314-win_amd64.whl
#
# Same source and patches as build_wheel.sh (see README.md). Needs network (git clone;
# the upstream CMake downloads its pinned ONNX Runtime), Visual Studio 2022 Build Tools
# with the C++ workload and a Windows SDK, git and uv.
# WorkDir: a short neutral path. MSBuild fails on long paths, and the build folder must
# not contain a user name (/d1trimfile removes it from __FILE__, the rest of the binary
# never sees it).
param(
    [string]$Python = "3.14",
    [string]$WorkDir = "C:\sb"
)
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path "$PSScriptRoot\..\..").Path
$Src = Join-Path $WorkDir "src"
$Envdir = Join-Path $WorkDir "env-$Python"
$Out = Join-Path $WorkDir "wheels"

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments -join ' ') failed with exit code $LASTEXITCODE" }
}

if (Test-Path $Src) { Remove-Item -Recurse -Force $Src }
New-Item -ItemType Directory -Force $WorkDir, $Out | Out-Null
# No CRLF conversion: the patches must apply byte for byte.
Invoke-Checked git @("-c", "core.autocrlf=false", "clone", "--quiet", "https://github.com/k2-fsa/sherpa-onnx", $Src)
Invoke-Checked git @("-C", $Src, "-c", "core.autocrlf=false", "checkout", "--quiet", "38016c6e0622e90bf417c35e8b47e0eb805af417")
$Patches = Get-ChildItem "$Root\packaging\sherpa-onnx\patches\*.patch" | Sort-Object Name | ForEach-Object FullName
Invoke-Checked git (@("-C", $Src, "-c", "core.autocrlf=false", "-c", "user.name=build", "-c", "user.email=build@localhost", "am", "--quiet") + $Patches)

$Py = Join-Path $Envdir "Scripts\python.exe"
if (-not (Test-Path $Py)) { Invoke-Checked uv @("venv", "-q", "-p", $Python, $Envdir) }
Invoke-Checked uv @("pip", "install", "-q", "-p", $Py, "setuptools==80.9.0", "wheel==0.45.1", "cmake==3.31.6", "pybind11==3.0.1", "numpy", "pip")

$Trim = "/d1trimfile:$WorkDir\"
$env:SHERPA_ONNX_CMAKE_ARGS = "-DCMAKE_BUILD_TYPE=Release -DSHERPA_ONNX_ENABLE_GPU=OFF -DSHERPA_ONNX_ENABLE_TESTS=OFF " +
    "-DSHERPA_ONNX_ENABLE_WEBSOCKET=OFF -DSHERPA_ONNX_ENABLE_BINARY=OFF " +
    "-DCMAKE_C_FLAGS_INIT=$Trim -DCMAKE_CXX_FLAGS_INIT=$Trim"  # _INIT keeps MSVC's defaults (/EHsc)
$env:PATH = "$Envdir\Scripts;$env:PATH"
Push-Location $Src
try {
    Invoke-Checked $Py @("-m", "pip", "wheel", "--no-build-isolation", "--no-deps", "-w", $Out, ".")
} finally {
    Pop-Location
}
Get-ChildItem "$Out\sherpa_onnx-2.0.3-*-win_amd64.whl" | ForEach-Object {
    "{0}  {1}  {2} bytes" -f (Get-FileHash -Algorithm SHA256 $_.FullName).Hash.ToLower(), $_.Name, $_.Length
}
