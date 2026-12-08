# Audiobook worker for a Windows PC.
# Installs whatever is missing (Python, ffmpeg, mutagen), fetches the current worker.py from the
# job server, and builds books until the queue is empty or you stop it.
# Needs token.txt and server.txt (e.g. http://100.64.0.1:8765) next to this script, or the environment
# variables ABW_TOKEN / ABW_SERVER. Both are remembered in C:\abw for the next start.
#
#   Start : double-click "Windows - start worker.cmd"   (extra options, e.g. -threads 4, can be passed to this script)
#   Stop  : Ctrl+C, or double-click "Windows - stop worker after current books.cmd"
#
# Nothing outside C:\abw is written. The only deletion is the old STOP file (printed when it happens).

param([int]$threads = 0)

# Not "Stop": Windows PowerShell 5.1 would treat any stderr output of python/winget as fatal. Failures are checked explicitly.
$ErrorActionPreference = "Continue"
$Work   = "C:\abw"

function Read-Setting($envName, $fileName) {
    # The environment variable wins, then the file next to this script, then the copy remembered in C:\abw.
    $value = [Environment]::GetEnvironmentVariable($envName)
    if ($value) { return $value.Trim() }
    foreach ($file in @((Join-Path $PSScriptRoot $fileName), (Join-Path $Work $fileName))) {
        if (Test-Path $file) { return (Get-Content $file -Raw).Trim() }
    }
    return $null
}

$Token  = Read-Setting "ABW_TOKEN" "token.txt"
$Server = Read-Setting "ABW_SERVER" "server.txt"
if (-not $Token)  { throw "No access token: put token.txt next to this script (or set ABW_TOKEN)." }
if (-not $Server) { throw "No server address: put server.txt (e.g. http://100.64.0.1:8765) next to this script (or set ABW_SERVER)." }
$Server = $Server.TrimEnd("/")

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
Set-Content -Path (Join-Path $Work "token.txt") -Value $Token -Encoding ascii      # remembered for the next start
Set-Content -Path (Join-Path $Work "server.txt") -Value $Server -Encoding ascii
$stopFile = Join-Path $Work "STOP"
if (Test-Path $stopFile) {
    Write-Host "Removing old stop file $stopFile"
    Remove-Item $stopFile
}

Write-Host "Fetching worker.py from $Server ..."
try {
    Invoke-WebRequest "$Server/bundle/worker.py" -Headers @{ "X-Token" = $Token } -OutFile (Join-Path $Work "worker.py") -UseBasicParsing -ErrorAction Stop
} catch {
    throw "Cannot reach the job server at $Server. Is the server PC on, Tailscale connected here, and server.py running there?"
}

# Keep this computer awake while the worker runs (released automatically when this window closes).
Add-Type -Namespace Abw -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags);'
[Abw.Power]::SetThreadExecutionState(0x80000001) | Out-Null    # ES_CONTINUOUS | ES_SYSTEM_REQUIRED

$workerArgs = @((Join-Path $Work "worker.py"), "--server", $Server, "--token", $Token, "--work", $Work)
if ($threads -gt 0) { $workerArgs += @("--threads", "$threads") }
Write-Host "== Starting worker (Ctrl+C to stop) =="
& python @workerArgs
