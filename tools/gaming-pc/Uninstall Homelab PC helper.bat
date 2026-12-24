@echo off
rem Removes the helper, its firewall rules and the AI containers (Ollama, Sunshine and Docker Desktop stay installed).
cd /d "%~dp0"
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -NoExit -File ""%~dp0uninstall.ps1""'"
