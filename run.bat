@echo off
setlocal
cd /d "%~dp0"

set "PYTHON="
if exist ".venv\Scripts\python.exe" (
    set "PYTHON=.venv\Scripts\python.exe"
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo Python 3.12 or newer was not found.
        echo Install Python, then run: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
        pause
        exit /b 1
    )
    set "PYTHON=python"
)

"%PYTHON%" app.py
if errorlevel 1 (
    echo.
    echo TikTok Archive exited with an error.
    echo Make sure dependencies are installed:
    echo   "%PYTHON%" -m pip install -r requirements.txt
    pause
)
endlocal
