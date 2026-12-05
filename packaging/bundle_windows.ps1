# Build the Windows bundle: a folder with its own Python, every dependency and the window
# runtime, packed as dist\stt-windows-x86_64.zip (its line is added to dist\SHA256SUMS).
# Extract anywhere and run stt.cmd install (install.ps1 does both).
#
#   powershell -ExecutionPolicy Bypass -File packaging\bundle_windows.ps1
#
# Same recipe as bundle.sh: uv's standalone CPython (relocatable, no venv), the locked
# wheels with hashes, STT's own wheel, the pinned Neutralino runtime. Needs uv and network.
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path "$PSScriptRoot\..").Path
$PyVer = "3.14.10"
Set-Location $Root

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments -join ' ') failed with exit code $LASTEXITCODE" }
}

$Version = (& uv run --no-sync python -c "import stt; print(stt.VERSION)").Trim()
$Name = "stt-$Version-windows-x86_64"
$Work = Join-Path $Root ".work\bundle-win"
$Out = Join-Path $Root "dist"
if (Test-Path $Work) { Remove-Item -Recurse -Force $Work }
$B = Join-Path $Work $Name
New-Item -ItemType Directory -Force $B, $Out | Out-Null

# 1. Python: a copy of uv's standalone build (no venv: a venv points back to its base).
# uv may fail afterwards on its "3.14" convenience link (seen with uv on Windows); the
# folder itself is checked below.
& uv python install -q $PyVer
$PyHome = Join-Path (& uv python dir).Trim() "cpython-$PyVer-windows-x86_64-none"
if (-not (Test-Path "$PyHome\python.exe") -or (Test-Path "$PyHome\pyvenv.cfg")) { throw "no standalone Python at $PyHome" }
Copy-Item -Recurse $PyHome "$B\python"
Remove-Item -Force -ErrorAction SilentlyContinue "$B\python\Lib\EXTERNALLY-MANAGED"
$Py = "$B\python\python.exe"

# 2. Dependencies exactly as locked (hashes checked), then STT itself.
Invoke-Checked uv @("export", "-q", "--frozen", "--no-dev", "--no-emit-project", "--format", "requirements-txt", "-o", "$Work\requirements.txt")
Invoke-Checked uv @("pip", "install", "-q", "--python", $Py, "--require-hashes", "-r", "$Work\requirements.txt")
Invoke-Checked uv @("build", "-q", "--wheel", "-o", "$Work\wheel")
$Wheel = Get-ChildItem "$Work\wheel\stt-$Version-*.whl" | Select-Object -First 1
Invoke-Checked uv @("pip", "install", "-q", "--python", $Py, "--no-deps", $Wheel.FullName)
# Console-script .exe files carry this build folder; STT runs through stt-launch.py.
Get-ChildItem "$B\python\Scripts" -Filter *.exe -ErrorAction SilentlyContinue | Remove-Item -Force
Remove-Item -Force -ErrorAction SilentlyContinue "$B\python\Lib\site-packages\stt-$Version.dist-info\direct_url.json"
# Bytecode records the folder it was compiled in; Python recompiles on the user's machine.
Get-ChildItem $B -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

# 3. The pinned window runtime (installed and hash-checked by neutralino-python).
$Rt = (& $Py -I -B -c "from neutralino import runtime; print(runtime.install().path)").Trim()
New-Item -ItemType Directory -Force "$B\runtime" | Out-Null
Copy-Item $Rt "$B\runtime\"
Copy-Item (Join-Path (Split-Path $Rt) "LICENSE.neutralinojs") "$B\runtime\"

# 4. Launchers, licence, short readme. stt-launch.py is what "stt install" registers
#    (run by pythonw.exe: no console window); stt.cmd is for a terminal.
@'
"""STT launcher for the Windows bundle: this folder's Python and window runtime."""

import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
os.environ["NEUTRALINO_RUNTIME"] = os.path.join(here, "runtime", "neutralino-win_x64.exe")
os.environ["STT_LAUNCHER"] = os.path.abspath(__file__)

from stt.app import main  # noqa: E402

sys.exit(main())
'@ | Set-Content -Encoding ascii "$B\stt-launch.py"
@'
@echo off
rem STT for a terminal: stt install, stt uninstall, stt toggle, stt quit, stt --version
"%~dp0python\python.exe" -I "%~dp0stt-launch.py" %*
'@ | Set-Content -Encoding ascii "$B\stt.cmd"
Copy-Item LICENSE "$B\LICENSE.txt"
@"
STT $Version for Windows 10/11 x64. https://github.com/bigbatmanorg/STT

  stt.cmd install      Start menu entry + start at sign-in, started now
  stt.cmd uninstall    remove them (then delete this folder)

Keep this folder where it is after "install": STT runs from it. Shortcut: Ctrl+Alt+D
(change it in Settings > Shortcut). Needs the WebView2 runtime (part of Windows 11).
Bundled: CPython (PSF licence), Neutralinojs runtime (MIT, runtime\LICENSE.neutralinojs),
the Python packages in python\Lib\site-packages (each with its licence).
"@ | Set-Content -Encoding ascii "$B\README.txt"

# 5. Self-contained checks, then pack.
if (Test-Path "$B\python\pyvenv.cfg") { throw "bundle Python is a venv" }
Invoke-Checked $Py @("-I", "-B", "-c", "import sys; p = sys.argv[1]; assert sys.prefix == sys.base_prefix and sys.prefix.startswith(p), sys.prefix", $B)
Invoke-Checked $Py @("-I", "-B", "$B\stt-launch.py", "--version")
Invoke-Checked $Py @("-I", "-B", "-c", "import sherpa_onnx, numpy, sounddevice, stt.app, stt.win32")
# No file may record this build folder or the user's home (UTF-8 or UTF-16 text).
$Check = @'
import os, sys
root, needles = sys.argv[1], [n for n in sys.argv[2:] if n]
pats = set()
for n in needles:
    for v in {n, n.replace("\\", "/"), n.lower(), n.lower().replace("\\", "/")}:
        pats |= {v.encode(), v.encode("utf-16-le")}
bad = []
for d, _, files in os.walk(root):
    for f in files:
        p = os.path.join(d, f)
        with open(p, "rb") as fh:
            data = fh.read()
        if any(x in data or x in data.lower() for x in pats):
            bad.append(p)
print("\n".join(bad))
sys.exit(1 if bad else 0)
'@
$Check | Set-Content -Encoding ascii "$Work\leakcheck.py"
& $Py -I -B "$Work\leakcheck.py" $B $B $env:USERPROFILE
if ($LASTEXITCODE -ne 0) { throw "files above record this machine's paths" }
Get-ChildItem $B -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

$Zip = Join-Path $Out "stt-windows-x86_64.zip"
if (Test-Path $Zip) { Remove-Item -Force $Zip }
$Pack = @'
import os, sys, zipfile
work, name, out = sys.argv[1:4]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for d, dirs, files in os.walk(os.path.join(work, name)):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(d, f)
            z.write(p, os.path.relpath(p, work))
'@
$Pack | Set-Content -Encoding ascii "$Work\pack.py"
Invoke-Checked $Py @("-I", "-B", "$Work\pack.py", $Work, $Name, $Zip)

$Hash = (Get-FileHash -Algorithm SHA256 $Zip).Hash.ToLower()
$Sums = Join-Path $Out "SHA256SUMS"
$Lines = @()
if (Test-Path $Sums) { $Lines = @(Get-Content $Sums | Where-Object { $_ -notmatch " stt-windows-x86_64\.zip$" }) }
$Lines += "$Hash  stt-windows-x86_64.zip"
[IO.File]::WriteAllText($Sums, (($Lines -join "`n") + "`n"))
"{0:N1} MB  {1}" -f ((Get-Item $Zip).Length / 1MB), $Zip
Get-Content $Sums
