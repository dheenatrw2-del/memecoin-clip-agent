@echo off
setlocal
cd /d "%~dp0"
echo ======================================================
echo MEMECOIN CLIPPING AGENT V1.4.2 - SCENE COMPOSER
echo ======================================================
echo.
py -3 render_scene_composition.py
if errorlevel 1 echo.
if errorlevel 1 echo Composition did not finish. Read the error above.
echo.
pause
endlocal
