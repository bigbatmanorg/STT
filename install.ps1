# Install or update STT on Windows 10/11 x64 (no administrator rights needed):
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/bigbatmanorg/STT/master/install.ps1 | iex"
#
# 1. uv, when it is not installed yet
# 2. STT with its own Python, as a uv tool (Windows needs nothing else)
# 3. Start menu entry and start at sign-in, started now
#
# Remove: stt uninstall; uv tool uninstall stt
# STT_PACKAGE installs another wheel (a file or a URL; testing).
$ErrorActionPreference = "Stop"
$Version = "0.3.0"
$Package = "https://github.com/bigbatmanorg/STT/releases/download/v$Version/stt-$Version-py3-none-any.whl"
if ($env:STT_PACKAGE) { $Package = $env:STT_PACKAGE }

if (-not [Environment]::Is64BitOperatingSystem) { throw "STT needs 64-bit Windows." }

# 1. uv
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv"
    powershell -NoProfile -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path += ";$env:USERPROFILE\.local\bin"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw "uv could not be installed; see https://docs.astral.sh/uv/" }
}

# 2. STT. Windows cannot replace the files of a running program: ask it to quit first.
$Stt = Join-Path (uv tool dir --bin) "stt.exe"
$Tool = Join-Path (uv tool dir) "stt"
function Get-Running { Get-Process | Where-Object { $_.Path -like "$Tool\*" } }
if (Get-Running) {
    & $Stt quit
    $Deadline = (Get-Date).AddSeconds(20)
    while (Get-Running) {
        if ((Get-Date) -gt $Deadline) { throw "The running STT did not quit; quit it from its tray menu and try again." }
        Start-Sleep -Milliseconds 200
    }
}
uv tool install --force --python 3.14 $Package
if ($LASTEXITCODE -ne 0) { throw "uv could not install STT (see above)." }

# 3. Start menu and sign-in
& $Stt install
if ($LASTEXITCODE -ne 0) { throw "'stt install' failed (see above)." }
# Bundles of releases up to 0.2.0
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue "$env:LOCALAPPDATA\Programs\STT\stt-*-windows-x86_64"
Write-Host "STT is installed and running (tray icon). Shortcut: Ctrl+Alt+D. Settings: Start menu or tray icon."
