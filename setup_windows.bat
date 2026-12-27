@echo off
setlocal
cd /d "%~dp0"
if errorlevel 1 (
    echo [ERROR] Could not open the project folder.
    pause
    exit /b 1
)

echo [AI Truck Radio] Checking the local Python environment...

if not exist ".venv\Scripts\python.exe" (
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3.13 -m venv ".venv"
        if errorlevel 1 py -3 -m venv ".venv"
    ) else (
        where python >nul 2>nul
        if errorlevel 1 (
            echo Python was not found. Install Python 3.13 and enable "Add python.exe to PATH".
            pause
            exit /b 1
        )
        python -m venv ".venv"
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo Failed to create venv. Check that Python 3 is installed.
    pause
    exit /b 1
)

if exist "requirements.txt" (
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --no-cache-dir -r "requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Failed to install requirements.txt.
        pause
        exit /b 1
    )
)
echo.
echo Done. Put your music into the music folder, then run run_radio.bat
echo.
pause
exit /b 0
