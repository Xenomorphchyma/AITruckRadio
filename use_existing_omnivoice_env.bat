@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo .venv not found. Run setup_windows.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" "tools\set_voice_mode.py" omnivoice --reuse
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
