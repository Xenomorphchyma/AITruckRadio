@echo off
setlocal
set "ROOT=%~dp0..\.."
cd /d "%ROOT%"
set "PYTHONUTF8=1"
set "HF_HOME=%CD%\.hf_cache"
set "HF_HUB_CACHE=%CD%\.hf_cache\hub"
set "HF_XET_CACHE=%CD%\.hf_cache\xet"
set "TORCH_HOME=%CD%\.torch_cache"
set "PIP_CACHE_DIR=%CD%\.pip_cache"
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
set "HF_XET_HIGH_PERFORMANCE=1"
if not exist ".venv_omnivoice\Scripts\python.exe" (
  echo .venv_omnivoice not found. Run scripts\omnivoice\install_omnivoice_windows.bat first.
  pause
  exit /b 1
)
".venv_omnivoice\Scripts\python.exe" -B -c "import huggingface_hub, hf_xet"
if not errorlevel 1 (
  echo [OK] Hugging Face acceleration is installed. No package changes needed.
  pause
  exit /b 0
)
".venv_omnivoice\Scripts\python.exe" -m pip install --no-cache-dir huggingface_hub==1.15.0 hf_xet==1.5.0
if errorlevel 1 (
  echo [ERROR] Hugging Face acceleration packages were not installed.
  pause
  exit /b 1
)
pause
exit /b 0
