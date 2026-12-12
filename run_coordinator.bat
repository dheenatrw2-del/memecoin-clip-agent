@echo off
setlocal
cd /d "%~dp0"
py -3 coordinator.py %*
if errorlevel 1 (
    python coordinator.py %*
)
echo.
pause
endlocal
