@echo off
rem Run on the SERVER PC: progress of the whole build (all computers), failed books, recent server activity.
set "REPO=%~dp0.."
if exist "%~dp0repo.txt" set /p REPO=<"%~dp0repo.txt"
if defined ABW_WORK (set "WORKDIR=%ABW_WORK%") else (set "WORKDIR=C:\AudiobookWork")
if not exist "%REPO%\audit.py" (
  echo This script is only for the server PC - project folder not found: %REPO%
  echo To help with the conversion from this computer, double-click "Windows - start worker.cmd" instead.
  pause
  exit /b 1
)
cd /d "%REPO%"
python audit.py --failed
echo.
echo Last lines of the job server log (remote computers):
powershell -NoProfile -Command "Get-Content '%WORKDIR%\server.log' -Tail 10"
pause
