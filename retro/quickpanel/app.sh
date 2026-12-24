#!/bin/bash
# Opens Homelab Retro from the panel: the menu makes room for it and comes back when it ends. Runs as root, the app as the player.
for L in "/roms2/ports/Homelab Retro.sh" "/roms/ports/Homelab Retro.sh" "/opt/system/Tools/Homelab Retro.sh"; do [ -f "$L" ] && break; done
[ -f "$L" ] || { /home/ark/quickpanel/qp banner "Homelab Retro is not on this console"; exit 1; }
trap 'systemctl start emulationstation' EXIT
systemctl stop emulationstation
cd /home/ark && runuser -u ark -- env HOME=/home/ark USER=ark XDG_RUNTIME_DIR="/run/user/$(id -u ark)" SDL_VIDEO_EGL_DRIVER=libEGL.so SDL_ASSERT=always_ignore bash "$L"
