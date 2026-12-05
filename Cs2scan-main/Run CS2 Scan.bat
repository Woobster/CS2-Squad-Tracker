@echo off
setlocal
title CS2 Scan
set "PY=%~dp0..\runtime\python.exe"
if not exist "%~dp0..\runtime\.ready" (
    echo CS2 Scan uses the Python that CS2 Squad Tracker sets up.
    echo Double-click Start.bat in the main folder once first, then run CS2 Scan again.
    echo.
    pause
    exit /b 1
)
echo CS2 Scan by Wrasko - https://wrasko.com/game/
echo.
"%PY%" "%~dp0cs2scan.py" %*
echo.
pause
endlocal
