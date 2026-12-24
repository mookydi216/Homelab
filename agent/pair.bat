@echo off
title Pair Homelab Watch
rem Double-click this (or the "Pair Homelab Watch" shortcut) to get the 5 pairing words.
rem %~dp0 is this file's folder, so it works wherever the agent is installed.
"%~dp0venv\Scripts\python.exe" "%~dp0agent.py" pair
echo.
pause
