@echo off
rem Homelab Desktop (Windows): makes a local venv on first run, then starts the app window.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
if not exist .venv\Scripts\python.exe (
  echo Homelab Desktop needs Python 3.10 or newer: https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
  pause
  exit /b 1
)
rem Install cryptography only when it is missing (not on every start: slow, and fails without internet)
.venv\Scripts\python.exe -c "import cryptography" 2>nul || .venv\Scripts\python.exe -m pip install -q cryptography
.venv\Scripts\python.exe homelab_desktop.py %*
if errorlevel 1 (
  echo.
  echo Homelab Desktop failed to start - see the error above.
  pause
)
