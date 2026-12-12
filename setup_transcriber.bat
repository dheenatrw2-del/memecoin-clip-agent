@echo off
setlocal
cd /d "%~dp0"
echo ================================================
echo Installing free local transcription engine
echo ================================================
echo This needs an internet connection once to download the local CPU tool and English speech model.
echo No API key, paid credit, or subscription is required.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_transcriber.ps1"
if errorlevel 1 (
  echo.
  echo INSTALLATION FAILED. Read the PowerShell error above and send it to Shemi.
  pause
  exit /b 1
)
echo.
echo Installation complete. Next, run run_moment_finder.bat.
pause
endlocal
