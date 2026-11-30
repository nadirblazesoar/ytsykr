@echo off
rem Winfall — visible-console launcher (fallback / debugging).
rem Double-click Winfall.vbs for the normal no-console launch.
rem The orb appears; hold Ctrl+Space and talk. First run asks for a key.
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
if not exist "%APPDATA%\Winfall" mkdir "%APPDATA%\Winfall"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m winfall app %*
) else (
    python -m winfall app %*
)
if errorlevel 1 (
    echo.
    echo Winfall exited with an error. Log: %APPDATA%\Winfall\winfall.log
    echo Check setup with:  python -m winfall doctor
    pause
)
endlocal
