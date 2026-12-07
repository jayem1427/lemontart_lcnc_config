<#
Ringdown installer for Windows (best effort: Windows is not a real-time system).

    powershell -ExecutionPolicy Bypass -File ringdown\packaging\install.ps1
    ... install.ps1 -SimOnly     simulator only: no SOEM, no GPL code, no Npcap needed
    ... install.ps1 -Window      also install pywebview (app window instead of a browser tab)

Needs: Python 3.10+, CMake 3.28+, Git, and the Visual Studio C++ build tools.
Real drives also need Npcap (https://npcap.com) installed with
"WinPcap API-compatible mode" ticked. Nothing here needs an elevated prompt.

Installs into %LOCALAPPDATA%\Ringdown (override with $env:RINGDOWN_PREFIX).
#>
param([switch]$SimOnly, [switch]$Window)
$ErrorActionPreference = 'Stop'

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$src = (Resolve-Path (Join-Path $here '..')).Path
$prefix = if ($env:RINGDOWN_PREFIX) { $env:RINGDOWN_PREFIX } else { Join-Path $env:LOCALAPPDATA 'Ringdown' }
$venv = Join-Path $prefix 'venv'
$py = Join-Path $venv 'Scripts\python.exe'

function Say($text) { Write-Host "`n$text" -ForegroundColor White }
function Note($text) { Write-Host "  $text" }
function Run {
    # run a native command and stop on a non-zero exit code
    $exe = $args[0]; $rest = @($args | Select-Object -Skip 1)
    & $exe @rest
    if ($LASTEXITCODE -ne 0) { throw "$exe failed with exit code $LASTEXITCODE" }
}

Say 'Checking what is needed'
$missing = @()
$python = if ($env:PYTHON) { $env:PYTHON } else { 'python' }
if (-not (Get-Command $python -ErrorAction SilentlyContinue)) { $missing += 'Python 3.10+ (winget install Python.Python.3.13)' }
if (-not (Get-Command cmake -ErrorAction SilentlyContinue)) { $missing += 'CMake 3.28+ (winget install Kitware.CMake)' }
if (-not $SimOnly -and -not (Get-Command git -ErrorAction SilentlyContinue)) { $missing += 'Git (winget install Git.Git)' }
if ($missing.Count -gt 0) {
    Note 'Missing. Install these, open a new terminal, and run this script again:'
    $missing | ForEach-Object { Note "  - $_" }
    exit 1
}
$pyver = & $python -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$pyver -lt [version]'3.10') { throw "Python 3.10 or newer is needed; found $pyver" }
Note "python $pyver"
$cmakever = ((& cmake --version)[0] -split ' ')[2] -replace '-.*', ''
if ([version]$cmakever -lt [version]'3.28') { throw "CMake 3.28 or newer is needed; found $cmakever" }
Note "cmake $cmakever"

Say "Python environment: $venv"
New-Item -ItemType Directory -Force -Path $prefix | Out-Null
if (-not (Test-Path $py)) { Run $python -m venv $venv; Note 'created' } else { Note 'keeping the existing one' }
Run $py -m pip --disable-pip-version-check -q install --upgrade pip

Say 'Building the core'
$build = Join-Path $prefix 'build'
$soem = if ($SimOnly) { 'OFF' } else { 'ON' }
if ($SimOnly) { Note 'simulator only (no SOEM)' } else { Note 'with SOEM (downloaded from GitHub on the first build)' }
Run cmake -S (Join-Path $src 'core') -B $build "-DRINGDOWN_WITH_SOEM=$soem"
Run cmake --build $build --config Release --parallel
Note 'built'
if ($SimOnly -or (Test-Path "$env:WINDIR\System32\wpcap.dll") -or (Test-Path "$env:WINDIR\System32\Npcap\wpcap.dll")) {
    Run ctest --test-dir $build -C Release --output-on-failure
    Note 'self-test passed (simulated drives)'
} else {
    Note 'self-test skipped: Npcap is not installed, so the library cannot load yet'
}

Say 'Installing the app'
$target = if ($Window) { "$src[window]" } else { $src }
$hadBuild = Test-Path (Join-Path $src 'build')
Run $py -m pip --disable-pip-version-check -q install $target
if (-not $hadBuild) { Remove-Item -Recurse -Force (Join-Path $src 'build') -ErrorAction SilentlyContinue }
Remove-Item -Recurse -Force (Join-Path $src 'ringdown.egg-info') -ErrorAction SilentlyContinue

$exe = Join-Path $venv 'Scripts\ringdown.exe'
$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
if (Test-Path $startMenu) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut((Join-Path $startMenu 'Ringdown.lnk'))
    $link.TargetPath = $exe
    $link.WorkingDirectory = $prefix
    $link.Description = 'EtherCAT servo tuning for CiA402 drives'
    $link.Save()
    Note 'Start menu entry: Ringdown'
}

Say 'Installed'
Note "Try it now, nothing moves:   & '$exe' serve --sim"
Note "Real drives:                 & '$exe'"
if (-not $SimOnly) {
    Say 'Before connecting to real drives'
    Note '1. Install Npcap from https://npcap.com with "WinPcap API-compatible mode" ticked.'
    Note '2. Turn off power saving on the network adapter (Energy Efficient Ethernet, Green Ethernet).'
    Note '3. Use a 2 to 4 ms cycle. Windows timing is fine for looking at drives and gentle moves;'
    Note '   do the real tuning from a Linux machine. Details: docs\PERMISSIONS.md'
}
