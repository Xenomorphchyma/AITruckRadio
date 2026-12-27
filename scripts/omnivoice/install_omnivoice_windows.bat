@echo off
setlocal
set "ROOT=%~dp0..\.."
cd /d "%ROOT%"
if errorlevel 1 (
  echo [ERROR] Could not open the project folder.
  pause
  exit /b 1
)

set "PYTHONUTF8=1"
set "HF_HOME=%CD%\.hf_cache"
set "HF_HUB_CACHE=%CD%\.hf_cache\hub"
set "HF_XET_CACHE=%CD%\.hf_cache\xet"
set "TORCH_HOME=%CD%\.torch_cache"
set "PIP_NO_CACHE_DIR=1"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
set "HF_XET_HIGH_PERFORMANCE=1"

rem This environment may be shared by projects outside the radio.
if exist ".venv_omnivoice\Scripts\python.exe" (
  ".venv_omnivoice\Scripts\python.exe" -B -c "import importlib.util as u,sys;sys.exit(0 if u.find_spec('omnivoice') else 1)"
  if not errorlevel 1 (
    echo [OmniVoice] Existing installation found. Verifying without package updates.
    goto verify
  )
)

if not exist ".venv_omnivoice\Scripts\python.exe" (
  echo [OmniVoice] Creating isolated venv: .venv_omnivoice
  where py >nul 2>nul
  if not errorlevel 1 (
    py -3.10 -m venv ".venv_omnivoice"
    if errorlevel 1 py -3 -m venv ".venv_omnivoice"
  ) else (
    python -m venv ".venv_omnivoice"
  )
)

if not exist ".venv_omnivoice\Scripts\python.exe" (
  echo [ERROR] Could not create .venv_omnivoice. Install Python 3.10+ and add it to PATH.
  pause
  exit /b 1
)

".venv_omnivoice\Scripts\python.exe" -B -m pip install torch==2.8.0+cu128 torchaudio==2.8.0+cu128 --extra-index-url https://download.pytorch.org/whl/cu128
if errorlevel 1 (
  echo [WARN] CUDA PyTorch install failed. Trying generic torch and torchaudio. This may be CPU-only.
  ".venv_omnivoice\Scripts\python.exe" -B -m pip install torch==2.8.0 torchaudio==2.8.0
)
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo [ERROR] PyTorch installation failed with exit code %RESULT%.
  pause
  exit /b %RESULT%
)
".venv_omnivoice\Scripts\python.exe" -B -m pip install -r requirements-omnivoice.txt
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo [ERROR] OmniVoice installation failed with exit code %RESULT%.
  pause
  exit /b %RESULT%
)

:verify
".venv_omnivoice\Scripts\python.exe" -B tools\omnivoice_probe.py
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo [ERROR] OmniVoice probe failed with exit code %RESULT%.
  pause
  exit /b %RESULT%
)

echo.
echo [OK] OmniVoice environment is ready.
echo First test: run scripts\tests\test_omnivoice_design.bat. No reference recording is required.
echo To use OmniVoice in the radio, run scripts\omnivoice\set_omnivoice_mode.bat.
echo Choose design in the panel or supply a recording and transcript for clone.
pause
exit /b 0
