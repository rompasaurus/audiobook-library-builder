@echo off
rem Run on dookintel: progress of the whole build (all computers) and any failed books.
if /i not "%COMPUTERNAME%"=="DOOKINTEL" (
  echo This script is only for dookintel - this is %COMPUTERNAME%.
  echo To help with the conversion from this computer, double-click "Windows - start worker.cmd" instead.
  pause
  exit /b 1
)
cd /d C:\CodingProjects\audiobook-library-builder
python audit.py --failed
echo.
echo Last lines of the job server log (remote computers):
powershell -NoProfile -Command "Get-Content C:\AudiobookWork\server.log -Tail 10"
pause
