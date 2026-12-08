# For the SERVER PC (the one with the audiobook drive). Starts what is not already running:
#   - server.py : the job server the other computers' workers talk to   (log: <work>\server.log)
#   - stage.py  : copies upcoming books to the staging SSD, if config.STAGE's drive exists (log: <work>\stage.log)
#   - build.py  : this PC's own builds, biggest books first             (log: <work>\build.log)
# All resume where they stopped. Safe to run twice: running programs are detected and left alone.
#
# The project folder is the parent of this script's folder (when run from the repo), or the path in
# repo.txt next to this script (when this folder is a copy, e.g. on a network share).

$Workers = 12          # books this PC builds in parallel
$Work    = if ($env:ABW_WORK) { $env:ABW_WORK } else { "C:\AudiobookWork" }

$Repo = Split-Path $PSScriptRoot -Parent
$repoFile = Join-Path $PSScriptRoot "repo.txt"
if (Test-Path $repoFile) { $Repo = (Get-Content $repoFile -Raw).Trim() }

if (-not (Test-Path (Join-Path $Repo "server.py"))) {
    Write-Host ""
    Write-Host "This script is only for the server PC (the one with the audiobook drive and the project folder)."
    Write-Host "Project folder not found: $Repo"
    Write-Host "To help with the conversion from this computer, double-click 'Windows - start worker.cmd' instead."
    exit 1
}

function Test-PythonScriptRunning($script) {
    [bool](Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
           Where-Object { $_.CommandLine -like "*$script*" })
}

function Start-PythonScript($script, $arguments, $log) {
    Write-Host "starting $script  (log: $log)"
    Start-Process cmd.exe -ArgumentList "/c", "python -u $script $arguments >> `"$log`" 2>&1" -WorkingDirectory $Repo -WindowStyle Hidden
}

if (Test-PythonScriptRunning "server.py") { Write-Host "server.py is already running" }
else { Start-PythonScript "server.py" "" "$Work\server.log" }

$stageDrive = (& python -c "import sys; sys.path.insert(0, r'$Repo'); import config, os; print(os.path.splitdrive(config.STAGE)[0])").Trim()
if (Test-PythonScriptRunning "stage.py") { Write-Host "stage.py is already running" }
elseif ($stageDrive -and -not (Test-Path "$stageDrive\")) { Write-Host "stage.py NOT started: staging drive $stageDrive is not connected (builds read the HDD directly)" }
else { Start-PythonScript "stage.py" "" "$Work\stage.log" }

if (Test-PythonScriptRunning "build.py") { Write-Host "build.py is already running" }
elseif (Test-Path "$Work\STOP") { Write-Host "build.py NOT started: $Work\STOP exists (delete it to let this PC build again)" }
else { Start-PythonScript "build.py" "--workers $Workers" "$Work\build.log" }
