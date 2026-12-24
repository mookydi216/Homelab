@echo off
title Homelab accounts
rem Double-click this (or the "Add Homelab Account" shortcut) to add or change accounts: each one gets
rem its own private cloud and photo library. Asks for Administrator (the account list is protected).
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    exit /b
)
cd /d "%~dp0"
"%~dp0venv\Scripts\python.exe" "%~dp0agent.py" account
echo.
pause
