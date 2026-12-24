@echo off
REM ===================================================================
REM  Make a Homelab Pen - double-click this on your HOME PC (Windows),
REM  with the USB stick plugged in. It finds the stick and your agent
REM  address for you and only asks what it must.
REM ===================================================================
setlocal
cd /d "%~dp0"
title Make a Homelab Pen

REM Find a Python to run with. Prefer the agent's own venv (always present on the
REM home PC), then any Python on PATH, then the Windows launcher 'py'.
set "PY="
if exist "..\agent\venv\Scripts\python.exe"          set "PY=..\agent\venv\Scripts\python.exe"
if not defined PY if exist "%ProgramData%\HomelabAgent\venv\Scripts\python.exe" set "PY=%ProgramData%\HomelabAgent\venv\Scripts\python.exe"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  where py >nul 2>nul && set "PY=py"
)
if not defined PY (
  echo No Python found on this PC.
  echo Install Python 3.11+ from https://www.python.org  ^(tick "Add python.exe to PATH"^),
  echo or run this from the folder next to your Homelab agent ^(it has its own Python^).
  echo.
  pause
  exit /b 1
)

"%PY%" make_pen.py
echo.
pause
endlocal
