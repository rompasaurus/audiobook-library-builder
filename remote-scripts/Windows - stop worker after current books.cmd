@echo off
rem Tells the worker on THIS PC to finish the books it is building and then exit (nothing is lost).
echo stop> C:\abw\STOP
echo Created C:\abw\STOP - the worker exits after its current books.
pause
