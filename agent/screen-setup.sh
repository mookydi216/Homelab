#!/bin/sh
# PC-screen server for the web UI on Linux (R9): x11vnc (open source), loopback only. Needs a logged-in
# X11 desktop. Saves the password into config.toml and (re)starts x11vnc + the agent, same as
# screen-setup.ps1 does for TightVNC on Windows - run once, "PC screen" works right after.
# Run:  ./screen-setup.sh   (Dir defaults to this script's own folder; pass one to override)
set -e
DIR="${1:-$(cd "$(dirname "$0")" && pwd)}"
CFG="$DIR/config.toml"
command -v x11vnc >/dev/null || { echo "install it first:  sudo apt install x11vnc   (or your distro's package)"; exit 1; }
if [ -z "${DISPLAY:-}" ]; then
  echo "No DISPLAY set - this needs to run inside a logged-in X11 desktop session (not over plain SSH)."
  exit 1
fi

HAVE_CFG=0
[ -f "$CFG" ] && grep -Eq '^\s*vnc_password\s*=\s*"\S' "$CFG" && HAVE_CFG=1
if [ "$HAVE_CFG" = 1 ]; then
  PW="$(sed -n 's/^vnc_password *= *"\(.*\)"/\1/p' "$CFG" | head -1)"
  echo "Reusing the password already in $CFG"
else
  PW="$(head -c 6 /dev/urandom | base64 | tr -d '+/=' | cut -c1-8)"
fi
mkdir -p "$HOME/.config/homelab" && x11vnc -storepasswd "$PW" "$HOME/.config/homelab/vncpass" >/dev/null

if [ -f "$CFG" ] && [ "$HAVE_CFG" != 1 ]; then
  if grep -Eq '^\s*\[screen\]' "$CFG"; then
    python3 - "$CFG" "$PW" <<'EOF'
import re, sys
path, pw = sys.argv[1:]
lines = open(path).read().splitlines()
out, in_screen, done = [], False, False
for l in lines:
    if re.match(r'^\s*\[screen\]', l):
        in_screen = True
    elif in_screen and re.match(r'^\s*\[', l):
        in_screen = False
    if in_screen and re.match(r'^\s*#?\s*vnc_password\s*=', l):
        l = f'vnc_password = "{pw}"'; done = True
    out.append(l)
if not done:
    for i, l in enumerate(out):
        if re.match(r'^\s*\[screen\]', l):
            out.insert(i + 1, f'vnc_password = "{pw}"')
            break
open(path, "w").write("\n".join(out) + "\n")
EOF
  else
    printf '\n[screen]\nvnc_port = 5900\nvnc_password = "%s"\n' "$PW" >> "$CFG"
  fi
  echo "Saved the screen password in $CFG"
elif [ ! -f "$CFG" ]; then
  echo "No config.toml at $DIR yet - run install.sh first. For now, add by hand:"
  echo "  [screen]  vnc_port = 5900  vnc_password = \"$PW\""
fi

# Restart any x11vnc we started before, then start a fresh one in the background (loopback only).
pkill -f "x11vnc .*-rfbauth $HOME/.config/homelab/vncpass" 2>/dev/null || true
nohup x11vnc -display "$DISPLAY" -localhost -rfbport 5900 -rfbauth "$HOME/.config/homelab/vncpass" \
  -forever -shared -bg -o "$HOME/.config/homelab/x11vnc.log" >/dev/null 2>&1 || true

# The agent reads the screen password when it starts: restart it, then check the screen server answers.
PY="$HOME/.venvs/homelab-agent/bin/python"
if [ -x "$PY" ] && [ -f "$DIR/agent.py" ]; then
  echo "Restarting the Homelab agent ..."
  (cd "$DIR" && "$PY" agent.py restart) || true
fi
UP=0
for _ in $(seq 1 10); do
  if python3 -c "import socket; socket.create_connection(('127.0.0.1', 5900), timeout=1).close()" 2>/dev/null; then UP=1; break; fi
  sleep 1
done
if [ "$UP" = 1 ]; then
  echo "OK: the PC screen server is running. Open Screens > PC screen in the web UI or the app."
else
  echo "The PC screen server is not answering on port 5900 yet. Check $HOME/.config/homelab/x11vnc.log, then run this script again."
fi
