@echo off
rem Run on the SERVER PC after a restart: starts the job server, the SSD stager and this PC's build
rem (each only if not already running).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-server-and-build-pc.ps1"
pause
