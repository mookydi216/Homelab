@echo off
rem Starts install.ps1 with administrator rights (Windows asks "allow changes?": say Yes).
cd /d "%~dp0"
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -NoExit -File ""%~dp0install.ps1""'"
