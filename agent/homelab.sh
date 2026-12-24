#!/usr/bin/env bash
# A numbered menu for everything you can do with the Homelab server, for people who'd rather not type
# commands. Each item runs one `agent.py` command (see `agent.py help`) and comes back here.
cd "$(dirname "$0")"
PY="${HOMELAB_PY:-$HOME/.venvs/homelab-agent/bin/python}"
[ -x "$PY" ] || { echo "The Homelab server isn't installed here yet - run ./install.sh first."; exit 1; }

run() { "$PY" agent.py "$@"; [ -n "$ONCE" ] && return; echo; read -r -p "Press Enter to go back to the menu..." _ || exit 0; }

# ./homelab.sh <number>: run that one item and exit (for shortcuts and scripts).
ONCE="${1:-}"
while true; do
  if [ -n "$ONCE" ]; then c="$ONCE"; else
  cat <<'MENU'

  Homelab Server Menu
  -------------------
   1) Show pairing words (pair a phone/watch)
   2) Status (is the server running?)
   3) Restart the server
   4) Accounts (add / change / delete)
   5) Update the server
   6) Change passwords
   7) New master control code
   8) Tunnel / away-from-home address
   9) Unblock a device
  10) SSH on/off and keys
  11) Show the log
  12) Uninstall
   0) Quit

MENU
  read -r -p "  Pick a number: " c || exit 0
  fi
  case "$c" in
    0) exit 0 ;;
    1) run pair ;;
    2) run status ;;
    3) run restart ;;
    4) run accounts ;;
    5) read -r -p "  The new release's agent folder (unpacked): " src
       [ -n "$src" ] && run update --from "$src" ;;
    6) run passwords ;;
    7) read -r -p "  Make a NEW master control code? The current one stops working. [y/N] " ok
       [[ "$ok" =~ ^[yY] ]] && run master-code new ;;
    8) run tunnel ;;
    9) run unblock ;;
    10) run ssh ;;
    11) run log ;;
    12) ./uninstall.sh; exit 0 ;;
    *) ;;
  esac
  [ -n "$ONCE" ] && exit 0
done
