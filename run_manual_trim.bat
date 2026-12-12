@echo off
setlocal
cd /d "%~dp0"
echo Manual trim fallback from V1.1. Use the moment finder for automatic candidate discovery.
echo.
py -3 clip_agent_manual.py %*
echo.
echo Press any key to close this window.
pause >nul
endlocal
