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
if not exist ".venv_omnivoice\Scripts\python.exe" (
  echo .venv_omnivoice not found. Run scripts\omnivoice\install_omnivoice_windows.bat first.
  pause
  exit /b 1
)
for %%F in ("references\maxim_ref.wav" "references\maxim_ref.txt") do (
  if not exist "%%~F" (
    echo [ERROR] Missing %%~F. To test without a recording, run scripts\tests\test_omnivoice_design.bat.
    pause
    exit /b 1
  )
)
".venv_omnivoice\Scripts\python.exe" -B tools\omnivoice_render.py --mode clone --output cache\test_omnivoice_clone_maxim.wav --text-file docs\omnivoice_prompt_examples\maxim_text.txt --instruct-file docs\omnivoice_prompt_examples\maxim_instruct.txt --ref-audio references\maxim_ref.wav --ref-text-file references\maxim_ref.txt --device auto --steps 16 --speed 1.0
set "TEST_EXIT=%ERRORLEVEL%"
if "%TEST_EXIT%"=="0" (
  echo Output: "%CD%\cache\test_omnivoice_clone_maxim.wav"
) else (
  echo [ERROR] OmniVoice test failed with exit code %TEST_EXIT%.
)
pause
exit /b %TEST_EXIT%
