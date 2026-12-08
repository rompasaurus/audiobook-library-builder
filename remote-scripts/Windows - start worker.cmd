@echo off
rem Double-click to set up (first time) and run the audiobook worker on this Windows PC.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-worker-windows.ps1" %*
pause
