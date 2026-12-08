@echo off
rem Run on dookintel after a restart: starts the job server and this PC's build (if not already running).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-server-and-build-pc.ps1"
pause
