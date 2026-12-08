# For dookintel (the PC with the audiobook drive). Starts what is not already running:
#   - server.py : the job server the other computers' workers talk to   (log: C:\AudiobookWork\server.log)
#   - build.py  : this PC's own builds, biggest books first             (log: C:\AudiobookWork\build.log)
# Both resume where they stopped. Safe to run twice: running programs are detected and left alone.

$Repo    = "C:\CodingProjects\audiobook-library-builder"
$Work    = "C:\AudiobookWork"
$Workers = 12          # books this PC builds in parallel

if ($env:COMPUTERNAME -ne "DOOKINTEL" -or -not (Test-Path "$Repo\server.py")) {
    Write-Host ""
    Write-Host "This script is only for dookintel (the PC with the audiobook drive) - this is $env:COMPUTERNAME."
    Write-Host "To help with the conversion from this computer, double-click 'Windows - start worker.cmd' instead."
    exit 1
}

function Test-PythonScriptRunning($script) {
    [bool](Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
           Where-Object { $_.CommandLine -like "*$script*" })
}

if (Test-PythonScriptRunning "server.py") {
    Write-Host "server.py is already running"
} else {
    Write-Host "starting server.py  (log: $Work\server.log)"
    Start-Process cmd.exe -ArgumentList "/c", "python -u server.py >> `"$Work\server.log`" 2>&1" -WorkingDirectory $Repo -WindowStyle Hidden
}

if (Test-PythonScriptRunning "build.py") {
    Write-Host "build.py is already running"
} elseif (Test-Path "$Work\STOP") {
    Write-Host "build.py NOT started: $Work\STOP exists (delete it to let this PC build again)"
} else {
    Write-Host "starting build.py with $Workers workers  (log: $Work\build.log)"
    Start-Process cmd.exe -ArgumentList "/c", "python -u build.py --workers $Workers >> `"$Work\build.log`" 2>&1" -WorkingDirectory $Repo -WindowStyle Hidden
}
