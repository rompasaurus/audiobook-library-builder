# Audiobook worker for a Windows PC (moople, dooktv-1, ...).
# Installs whatever is missing (Python, ffmpeg, mutagen), fetches the current worker.py from the
# job server on dookintel, and builds books until the queue is empty or you stop it.
#
#   Start : double-click "Windows - start worker.cmd"   (extra options, e.g. -threads 4, can be passed to this script)
#   Stop  : Ctrl+C, or double-click "Windows - stop worker after current books.cmd"
#
# Nothing outside C:\abw is written. The only deletion is the old STOP file (printed when it happens).

param([int]$threads = 0)

# Not "Stop": Windows PowerShell 5.1 would treat any stderr output of python/winget as fatal. Failures are checked explicitly.
$ErrorActionPreference = "Continue"
$Server = "http://100.123.110.40:8765"
$Work   = "C:\abw"
$Token  = (Get-Content (Join-Path $PSScriptRoot "token.txt") -Raw).Trim()

function Update-PathFromRegistry {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}

function Test-RealPython {
    # The Microsoft Store "python" alias exists but does nothing useful; check it really runs.
    try { & python -c "import sys" 2>$null; return $LASTEXITCODE -eq 0 } catch { return $false }
}

Write-Host "== Audiobook worker setup =="

if (-not (Test-RealPython)) {
    Write-Host "Installing Python 3.13 (winget)..."
    winget install -e --id Python.Python.3.13 --accept-source-agreements --accept-package-agreements
    Update-PathFromRegistry
    if (-not (Test-RealPython)) { throw "Python still not found - close this window and start the script again." }
}
Write-Host ("Python : " + (& python --version))

if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "Installing ffmpeg (winget)..."
    winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
    Update-PathFromRegistry
    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { throw "ffmpeg still not found - close this window and start the script again." }
}
Write-Host ("ffmpeg : " + (Get-Command ffmpeg).Source)

& python -c "import mutagen" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing mutagen (pip)..."
    & python -m pip install --user --quiet mutagen
    & python -c "import mutagen" 2>$null
    if ($LASTEXITCODE -ne 0) { throw "mutagen could not be installed (python -m pip install mutagen)." }
}

New-Item -ItemType Directory -Force $Work | Out-Null
$stopFile = Join-Path $Work "STOP"
if (Test-Path $stopFile) {
    Write-Host "Removing old stop file $stopFile"
    Remove-Item $stopFile
}

Write-Host "Fetching worker.py from $Server ..."
try {
    Invoke-WebRequest "$Server/bundle/worker.py" -Headers @{ "X-Token" = $Token } -OutFile (Join-Path $Work "worker.py") -UseBasicParsing -ErrorAction Stop
} catch {
    throw "Cannot reach the job server at $Server. Is dookintel on, Tailscale connected here, and server.py running there?"
}

# Keep this computer awake while the worker runs (released automatically when this window closes).
Add-Type -Namespace Abw -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags);'
[Abw.Power]::SetThreadExecutionState(0x80000001) | Out-Null    # ES_CONTINUOUS | ES_SYSTEM_REQUIRED

$workerArgs = @((Join-Path $Work "worker.py"), "--server", $Server, "--token", $Token, "--work", $Work)
if ($threads -gt 0) { $workerArgs += @("--threads", "$threads") }
Write-Host "== Starting worker (Ctrl+C to stop) =="
& python @workerArgs
