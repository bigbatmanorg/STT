# Install or update STT on Windows 10/11 x64 (no administrator rights needed):
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/bigbatmanorg/STT/master/install.ps1 | iex"
#
# 1. checks the machine (64-bit Windows 10 or 11, WebView2 runtime);
# 2. downloads the latest release bundle, checks its SHA-256, unpacks it into
#    %LOCALAPPDATA%\Programs\STT\;
# 3. runs "stt install": Start menu entry and start at sign-in, started now (a running
#    older version is asked to quit first); then removes older versions.
#
# STT_RELEASE_URL overrides the download location (a URL or a local folder; testing).
# Remove: & "$env:LOCALAPPDATA\Programs\STT\stt-<version>-windows-x86_64\stt.cmd" uninstall
# (quits STT, removes the Start menu entry and start at sign-in), then delete
# %LOCALAPPDATA%\Programs\STT. Settings and the model stay in %APPDATA% / %LOCALAPPDATA%.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # PowerShell 5.1 downloads slowly with the bar

function Stop-Install([string]$Message) {
    Write-Host "STT install: $Message" -ForegroundColor Red
    throw "STT install: $Message"
}

$RepoUrl = "https://github.com/bigbatmanorg/STT"
$Base = if ($env:STT_RELEASE_URL) { $env:STT_RELEASE_URL } else { "$RepoUrl/releases/latest/download" }
$Dest = Join-Path $env:LOCALAPPDATA "Programs\STT"
$Asset = "stt-windows-x86_64.zip"

# 1. Machine
if (-not [Environment]::Is64BitOperatingSystem) { Stop-Install "STT needs 64-bit Windows." }
if ([Environment]::OSVersion.Version.Major -lt 10) { Stop-Install "STT needs Windows 10 or 11." }
$WebView = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
$WebViewKeys = @(
    "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$WebView",
    "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$WebView",
    "HKCU:\Software\Microsoft\EdgeUpdate\Clients\$WebView"
)
$HasWebView = $false
foreach ($k in $WebViewKeys) {
    $pv = (Get-ItemProperty -Path $k -Name pv -ErrorAction SilentlyContinue).pv
    if ($pv -and $pv -ne "0.0.0.0") { $HasWebView = $true }
}
if (-not $HasWebView) {
    Stop-Install "the Microsoft Edge WebView2 runtime is missing (Windows 11 has it). Install it from https://developer.microsoft.com/microsoft-edge/webview2/ and run this again."
}

# 2. Download, check, unpack
$Tmp = Join-Path ([IO.Path]::GetTempPath()) ("stt-install-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $Tmp | Out-Null
try {
    foreach ($File in @($Asset, "SHA256SUMS")) {
        $Target = Join-Path $Tmp $File
        if (Test-Path -LiteralPath $Base -PathType Container) {
            Copy-Item -LiteralPath (Join-Path $Base $File) $Target
        } else {
            Write-Host "Downloading $Base/$File"
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            try { Invoke-WebRequest -UseBasicParsing -Uri "$Base/$File" -OutFile $Target }
            catch { Stop-Install "download failed: $Base/$File ($($_.Exception.Message))" }
        }
    }
    $Expected = (Get-Content (Join-Path $Tmp "SHA256SUMS") | Where-Object { $_ -match " $([regex]::Escape($Asset))$" } | Select-Object -First 1)
    if (-not $Expected) { Stop-Install "SHA256SUMS has no line for $Asset." }
    $Actual = (Get-FileHash -Algorithm SHA256 (Join-Path $Tmp $Asset)).Hash.ToLower()
    if ($Actual -ne $Expected.Split(" ")[0].ToLower()) { Stop-Install "the download does not match its SHA-256 checksum; try again later." }

    Expand-Archive -LiteralPath (Join-Path $Tmp $Asset) -DestinationPath (Join-Path $Tmp "x")
    $Unpacked = Get-ChildItem (Join-Path $Tmp "x") -Directory -Filter "stt-*-windows-x86_64" | Select-Object -First 1
    if (-not $Unpacked -or -not (Test-Path (Join-Path $Unpacked.FullName "stt.cmd"))) { Stop-Install "the bundle has an unexpected layout." }
    $Name = $Unpacked.Name
    New-Item -ItemType Directory -Force $Dest | Out-Null
    $Final = Join-Path $Dest $Name
    if (Test-Path $Final) {
        # Reinstalling the same version: it may be running from there.
        & (Join-Path $Final "stt.cmd") quit 2>$null | Out-Null
        Start-Sleep -Milliseconds 500
        Remove-Item -Recurse -Force $Final
    }
    Move-Item $Unpacked.FullName $Final
} finally {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $Tmp
}

# 3. Register and start; then drop older versions (STT now runs the new one)
& (Join-Path $Final "stt.cmd") install
if ($LASTEXITCODE -ne 0) { Stop-Install "'stt install' failed (exit $LASTEXITCODE)." }
Get-ChildItem $Dest -Directory -Filter "stt-*-windows-x86_64" | Where-Object { $_.Name -ne $Name } | ForEach-Object {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $_.FullName
}
$Version = $Name -replace "^stt-", "" -replace "-windows-x86_64$", ""
Write-Host ""
Write-Host "STT $Version is installed and running (tray icon). Shortcut: Ctrl+Alt+D."
Write-Host "Open Settings from the Start menu (STT) or the tray icon."
