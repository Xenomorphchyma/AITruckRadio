@echo off
setlocal
set "ROOT=%~dp0..\.."
cd /d "%ROOT%"
if not exist ".venv\Scripts\python.exe" ( echo Local venv not found. Run setup_windows.bat first. & pause & exit /b 1 )
".venv\Scripts\python.exe" "tools\set_voice_mode.py" piper
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
