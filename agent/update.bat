@echo off
title Update Homelab Server
rem Double-click this in the NEW release's agent folder to update the installed Homelab server to it.
rem Nothing is asked and nothing is lost: settings, passwords, accounts, keys and data stay; only the
rem program files change. If the new version doesn't start, the old one is put back by itself.
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    exit /b
)
set "HL=%ProgramData%\HomelabAgent"
if not exist "%HL%\venv\Scripts\python.exe" (
    echo The Homelab server isn't installed on this PC yet - run "Setup Homelab Server.bat" instead.
    pause
    exit /b 1
)
"%HL%\venv\Scripts\python.exe" "%~dp0server_update.py" --from "%~dp0." --to "%HL%"
echo.
pause
