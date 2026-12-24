@echo off
REM Launch the Homelab Pen from the USB (Windows). It runs from the pen and wipes its own
REM temp folder on exit. Python priority:
REM   1) a self-contained Python carried on the pen (.runtime-embed, from tools\fetch-runtime.ps1)
REM   2) a private venv built from the PC's own Python (.runtime)
setlocal
cd /d "%~dp0"

REM 1) Bundled, fully self-contained runtime — nothing needed on the host.
if exist ".runtime-embed\python.exe" (
  set "PENPY=.runtime-embed\python.exe"
  goto run
)

REM 2) Build a venv from the host's Python the first time.
where python >nul 2>nul
if errorlevel 1 (
  echo No Python on this computer and no bundled runtime on the pen.
  echo On a PC with internet, run  tools\fetch-runtime.ps1  once to make the pen self-contained,
  echo or install Python 3.11+ from python.org ^(tick "Add to PATH"^).
  pause
  exit /b 1
)
if not exist ".runtime\Scripts\python.exe" (
  echo First run on this pen: creating a private Python environment on the pen...
  echo ^(this can take a minute on a USB stick - please wait, do not close this window^)
  python -m venv ".runtime"
  if exist "wheels\*.whl" (
    REM Offline: install from the bundled wheels, no network needed.
    ".runtime\Scripts\python.exe" -m pip install --quiet --no-index --find-links wheels cryptography
  ) else (
    ".runtime\Scripts\python.exe" -m pip install --quiet --upgrade pip
    ".runtime\Scripts\python.exe" -m pip install --quiet cryptography
  )
)
set "PENPY=.runtime\Scripts\python.exe"

REM Make sure cryptography is really there (fall back to online if the bundled wheels didn't match).
"%PENPY%" -c "import cryptography" >nul 2>nul
if errorlevel 1 (
  echo Installing cryptography...
  "%PENPY%" -m pip install --quiet cryptography
)

:run
REM Graphical UI in your browser by default; run "run.bat cli" for the text menu.
if /I "%~1"=="cli" (
  "%PENPY%" pen.py
) else (
  "%PENPY%" webui.py
)
if errorlevel 1 (
  echo.
  echo The pen stopped with an error ^(see the messages above^).
  pause
)
endlocal
