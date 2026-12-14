@echo off
setlocal
cd /d "%~dp0"
py -3 dashboard.py %*
if errorlevel 1 (
    python dashboard.py %*
)
echo.
pause
endlocal
