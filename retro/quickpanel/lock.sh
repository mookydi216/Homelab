#!/bin/sh
# The frame rate lock (lock.c) has to be inside a game from its first moment, so the console's menu hands it to everything it
# starts:  lock.sh on | off . It counts from the next start of the menu. $LIB is the loader's own word for "the folder for
# 64 or 32 bit programs", so both kinds of game get the right file.
D=/etc/systemd/system/emulationstation.service.d; F="$D/quickpanel.conf"
if [ "$1" = off ]; then
  [ -f "$F" ] || exit 0
  rm -f "$F"; rmdir "$D" 2>/dev/null; systemctl daemon-reload; exit 0
fi
H=/home/ark/quickpanel
[ -f "$H/lib/aarch64-linux-gnu/quicklock.so" ] || exit 0
systemctl cat emulationstation.service >/dev/null 2>&1 || exit 0
# only when it really loads here: a bad file would put a warning in front of every program
if ! LD_PRELOAD="$H/lib/aarch64-linux-gnu/quicklock.so" /bin/true 2>/dev/null || [ -n "$(LD_PRELOAD="$H/lib/aarch64-linux-gnu/quicklock.so" /bin/true 2>&1)" ]; then
  echo "the frame rate lock does not work on this system"; exec sh "$0" off
fi
N='[Service]
Environment="LD_PRELOAD='"$H"'/$LIB/quicklock.so"'
[ "$(cat "$F" 2>/dev/null)" = "$N" ] && exit 0
mkdir -p "$D" && printf '%s\n' "$N" > "$F" && systemctl daemon-reload
