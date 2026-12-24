#!/bin/sh
# home.sh install|remove : Homelab Home, the menu that can take the place of the console's own. Not here yet? Then it comes from GitHub.
D="$(cd "$(dirname "$0")" && pwd)"
if [ ! -f "$D/home/install.sh" ]; then
  S=$(python3 "$D/github.py" home now 2>/dev/null); [ -f "$S/install.sh" ] || { echo "The download did not work"; exit 1; }
  cp -r "$S" "$D/home" && rm -rf "$D/home/quickpanel"; chown -R ark:ark "$D/home" 2>/dev/null
fi
exec sh "$D/home/install.sh" "$1"
