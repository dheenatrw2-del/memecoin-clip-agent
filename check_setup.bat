@echo off
setlocal
cd /d "%~dp0"
echo === Checking Python ===
py -3 --version
if errorlevel 1 echo Python launcher was not found.
echo.
echo === Checking FFmpeg ===
where ffmpeg
if errorlevel 1 echo FFmpeg was not found in PATH.
echo.
echo === Checking FFprobe ===
where ffprobe
if errorlevel 1 echo FFprobe was not found in PATH.
echo.
echo === Checking local Whisper (needed only for new full-video moment finding) ===
if exist "tools\whisper-cli.exe" (echo whisper-cli.exe found) else (echo Whisper not installed. Run setup_transcriber.bat.)
if exist "models\ggml-tiny.en-q5_1.bin" (echo English tiny model found) else (echo Whisper model not installed. Run setup_transcriber.bat.)
echo.
echo === Checking animated caption support ===
ffmpeg -hide_banner -filters 2>nul | findstr /C:" ass "
if errorlevel 1 echo WARNING: FFmpeg ASS/libass filter not detected. Captions cannot be burned in until a full FFmpeg build with libass is installed.
echo.
echo.
echo === Checking scene detection support ===
ffmpeg -hide_banner -filters 2>nul | findstr /C:"scdet"
if errorlevel 1 echo WARNING: FFmpeg scdet filter not detected. V1.4 scene storyboard may be skipped.
echo === Existing-clip review does not need Whisper when a matching SRT sidecar exists ===
echo === Memory reminder ===
echo Close browsers and other heavy apps before local transcription if RAM is low.
echo.
pause
endlocal
