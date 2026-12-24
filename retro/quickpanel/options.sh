#!/bin/bash
# One page of the console's Options (a script in /opt/system), run the way the menu runs it: the menu makes room for it
# and comes back when it ends.
[ -f "$1" ] || exit 1
trap 'printf "\033[H\033[2J" > /dev/tty1; systemctl start emulationstation' EXIT
systemctl stop emulationstation
chmod 666 /dev/tty1; printf "\033[H\033[2J" > /dev/tty1
cd /home/ark && runuser -u ark -- env HOME=/home/ark USER=ark TERM=linux XDG_RUNTIME_DIR="/run/user/$(id -u ark)" \
  SDL_VIDEO_EGL_DRIVER=libEGL.so bash "$1" > /dev/tty1 2>&1 < /dev/tty1
