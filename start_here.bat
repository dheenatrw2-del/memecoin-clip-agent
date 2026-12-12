@echo off
setlocal
cd /d "%~dp0"
:MENU
cls
echo ======================================================
echo MEMECOIN CLIPPING AGENT V1.4.2 - START HERE
echo ======================================================
echo.
echo 1. Review clips ALREADY rendered by V1.3.x (creates storyboard + edit CSV)
echo 2. Render a reviewed scene composition plan
echo 3. Find and render clips from a FULL original video (old workflow)
echo 4. Check Python / FFmpeg / Whisper setup
echo 5. Exit
echo.
choice /C 12345 /N /M "Choose 1, 2, 3, 4 or 5: "
if errorlevel 5 goto END
if errorlevel 4 goto CHECK
if errorlevel 3 goto FULL
if errorlevel 2 goto COMPOSE
if errorlevel 1 goto REVIEW
:REVIEW
py -3 review_existing_clips.py
echo.
pause
goto MENU
:COMPOSE
py -3 render_scene_composition.py
echo.
pause
goto MENU
:FULL
py -3 moment_finder.py
echo.
pause
goto MENU
:CHECK
call check_setup.bat
goto MENU
:END
endlocal
