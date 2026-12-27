@echo off
setlocal
set "ROOT=%~dp0..\.."
cd /d "%ROOT%"
if errorlevel 1 ( echo Could not open project root. & pause & exit /b 1 )
if not exist ".venv\Scripts\python.exe" (
  call "%ROOT%\setup_windows.bat"
  if errorlevel 1 exit /b 1
)
if not exist ".venv\Scripts\python.exe" ( echo Local Python venv is still missing. Setup failed. & pause & exit /b 1 )
set "PYTHONUTF8=1"
set "PIP_NO_CACHE_DIR=1"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
".venv\Scripts\python.exe" -B -c "from importlib.metadata import version; version('piper-tts')" 2>nul
if not errorlevel 1 goto voices
echo Installing Piper into local .venv...
".venv\Scripts\python.exe" -B -m pip install piper-tts==1.4.2
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo [ERROR] Piper install failed with exit code %RESULT%.
  pause
  exit /b %RESULT%
)

:voices
".venv\Scripts\python.exe" -B "tools\setup_piper_voice.py"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" echo [ERROR] Piper voice setup failed with exit code %RESULT%.
pause
exit /b %RESULT%
