@echo off
title Stop the Homelab server on this PC
rem Double-click AFTER the new server is up and synced. Stops this PC's Homelab server and its tunnel
rem and keeps them from starting again at boot. Nothing is deleted: settings, keys and data stay.
rem To bring it back:  schtasks /Change /TN "Homelab Agent" /ENABLE  and  schtasks /Run /TN "Homelab Agent"
rem                    (the same two for "Homelab Tunnel")
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
    exit /b
)
for %%T in ("Homelab Agent" "Homelab Tunnel") do (
    schtasks /End /TN %%T >nul 2>&1
    schtasks /Change /TN %%T /DISABLE >nul 2>&1 && echo Stopped and switched off: %%~T
)
rem The named tunnel can also run as its own Windows service; left running, half of all requests fail.
sc stop Cloudflared >nul 2>&1
sc config Cloudflared start= disabled >nul 2>&1 && echo Stopped and switched off: Cloudflared service
taskkill /IM cloudflared.exe /F >nul 2>&1
echo.
echo This PC's Homelab server is off. The new server now answers alone.
pause
