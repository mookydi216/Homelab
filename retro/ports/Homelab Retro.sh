#!/bin/bash
# Homelab Retro - EmulationStation "Ports" entry for dArkOS/ArkOS (2026-12-17).
# Opens the app (retro-gui.py, the phone app's look) with the D-pad mapped to keys by gptokeyb, like other dArkOS
# tools; without pygame it falls back to the blue `dialog` menu (retro-tui.py). install.sh fills in HOMELAB_RETRO_DIR.
#   D-pad = move · A = select · B = back · L1/R1 = tabs · Start+Select = quit

HOMELAB_RETRO_DIR="${HOMELAB_RETRO_DIR:-@HERE@}"
CURR_TTY="/dev/tty1"
export TERM=linux

[ -f "$HOMELAB_RETRO_DIR/retro-gui.py" ] || HOMELAB_RETRO_DIR="$(dirname "$(find /roms2 /roms "$HOME" -maxdepth 3 -name retro-gui.py 2>/dev/null | head -1)")"
cd "$HOMELAB_RETRO_DIR" || exit 1

sudo -n chmod 666 "$CURR_TTY" 2>/dev/null || true
printf "\033[H\033[2J\e[?25l" > "$CURR_TTY"

GPTK=""
for g in /opt/inttools/gptokeyb /usr/local/bin/gptokeyb /opt/gptokeyb/gptokeyb; do [ -x "$g" ] && { GPTK="$g"; break; }; done
if python3 -c "import pygame" 2>/dev/null; then
    APP=(python3 "$HOMELAB_RETRO_DIR/retro-gui.py" --fullscreen)
    KEYS="$HOMELAB_RETRO_DIR/homelab-retro.gptk"
else
    APP=(python3 "$HOMELAB_RETRO_DIR/retro-tui.py" --tty "$CURR_TTY")
    KEYS=/opt/inttools/keys.gptk
    ORIGINAL_FONT=$(setfont -v 2>&1 | grep -o '/.*\.psf.*')
    [ -f /usr/share/consolefonts/Lat7-TerminusBold22x11.psf.gz ] && setfont /usr/share/consolefonts/Lat7-TerminusBold22x11.psf.gz 2>/dev/null
fi
if [ -n "$GPTK" ] && [ -f "$KEYS" ]; then
    "$GPTK" -1 "python3" -c "$KEYS" >/dev/null 2>&1 &
    GPTK_PID=$!
fi

cleanup() {
    [ -n "${GPTK_PID:-}" ] && kill "$GPTK_PID" 2>/dev/null
    printf "\033[H\033[2J\e[?25h" > "$CURR_TTY"
    [ -n "${ORIGINAL_FONT:-}" ] && setfont "$ORIGINAL_FONT" 2>/dev/null
}
trap cleanup EXIT

"${APP[@]}"
