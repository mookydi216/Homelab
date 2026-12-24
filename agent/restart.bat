@echo off
title Restart Homelab Server
rem Double-click this (or the "Restart Homelab Server" shortcut) to restart the Homelab agent.
rem It asks for Administrator (the agent runs as a system task), stops it - including any old copy
rem left running - starts it again and waits until it answers.
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    exit /b
)
cd /d "%~dp0"
"%~dp0venv\Scripts\python.exe" "%~dp0agent.py" restart
echo.
pause
