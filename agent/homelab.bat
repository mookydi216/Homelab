@echo off
setlocal EnableExtensions
title Homelab Server Menu
rem A numbered menu for everything you can do with the Homelab server, for people who'd rather not
rem type commands. Each item runs one `agent.py` command (see `agent.py help`) and comes back here.
rem Items that change the server ask for Administrator; the others don't.
cd /d "%~dp0"
set "PY=%~dp0venv\Scripts\python.exe"
if not exist "%PY%" (
    echo The Homelab server isn't installed in this folder - run install-windows.ps1 first.
    pause
    exit /b 1
)
rem homelab.bat --run <command...>: the elevated copy started for one item.
if /i "%~1"=="--run" goto run
rem homelab.bat <number>: run that one item and exit (for shortcuts and scripts).
set "once="
set "empty=0"
if not "%~1"=="" (
    set "once=1"
    set "c=%~1"
    goto pick
)

:menu
echo.
echo   Homelab Server Menu
echo   -------------------
echo    1) Show pairing words (pair a phone/watch)
echo    2) Status (is the server running?)
echo    3) Restart the server
echo    4) Accounts (add / change / delete)
echo    5) Update the server
echo    6) Change passwords
echo    7) New master control code
echo    8) Tunnel / away-from-home address
echo    9) Unblock a device
echo   10) SSH on/off and keys
echo   11) Show the log
echo   12) Uninstall
echo    0) Quit
echo.
set "c="
set /p "c=  Pick a number: "
rem No input at all, again and again: the keyboard is gone (input was piped and ran out) - stop.
if not defined c (set /a empty+=1) else (set "empty=0")
if %empty% GEQ 20 exit /b 0
:pick
if "%c%"=="0" exit /b 0
if "%c%"=="1" call :user pair
if "%c%"=="2" call :user status
if "%c%"=="3" call :admin restart
if "%c%"=="4" call :admin accounts
if "%c%"=="5" call :update
if "%c%"=="6" call :admin passwords
if "%c%"=="7" call :newcode
if "%c%"=="8" call :admin tunnel
if "%c%"=="9" call :admin unblock
if "%c%"=="10" call :admin ssh
if "%c%"=="11" call :admin log
if "%c%"=="12" call :uninstall
if defined once exit /b 0
goto menu

:user
"%PY%" "%~dp0agent.py" %*
echo.
pause
exit /b

:admin
net session >nul 2>&1
if not errorlevel 1 goto user
echo   (asking for Administrator...)
powershell -NoProfile -Command "Start-Process -Verb RunAs -Wait -FilePath '%~f0' -ArgumentList '--run %*'"
exit /b

:update
echo.
echo   Unpack the new release first. Then drag its "agent" folder into this window (or type its path).
set "src="
set /p "src=  New release folder: "
if not defined src exit /b
set "src=%src:"=%"
call :admin update --from "%src%"
exit /b

:newcode
set "ok="
set /p "ok=  Make a NEW master control code? The current one stops working. [y/N] "
if /i "%ok%"=="y" call :admin master-code new
exit /b

:uninstall
set "ok="
set /p "ok=  Uninstall the Homelab server from this PC? [y/N] "
if /i not "%ok%"=="y" exit /b
powershell -NoProfile -Command "Start-Process -Verb RunAs -Wait -FilePath powershell -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"%~dp0uninstall-windows.ps1\"'"
exit 0

:run
shift
set "args="
:collect
if "%~1"=="" goto go
set args=%args% %1
shift
goto collect
:go
"%PY%" "%~dp0agent.py"%args%
echo.
pause
exit /b
