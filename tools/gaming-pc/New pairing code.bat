@echo off
rem Makes a new 6-digit pairing code (when the server lost the pairing). Asks for administrator rights.
cd /d "%~dp0"
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -NoExit -File ""%~dp0install.ps1"" -NewCode'"
