@echo off
rem Run on dookintel: progress of the whole build (all computers) and any failed books.
cd /d C:\CodingProjects\audiobook-library-builder
python audit.py --failed
echo.
echo Last lines of the job server log (remote computers):
powershell -NoProfile -Command "Get-Content C:\AudiobookWork\server.log -Tail 10"
pause
