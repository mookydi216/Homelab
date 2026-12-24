@echo off
REM Double-click to set up this computer as your Homelab server (one step).
cd /d "%~dp0"
where py >nul 2>nul && ( py -3 setup-server.py ) || ( python setup-server.py )
echo.
pause
