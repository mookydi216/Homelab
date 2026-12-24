#!/bin/sh
# Homelab Retro - one-shot installer. Copy this whole `retro/` folder onto the handheld (SD card
# for the R36H, home folder for Retroid/Armada), then run this script once from inside it:
#
#   cd /roms2/homelab-retro   (or wherever you copied it)
#   sh install.sh
#
# It detects which of the two it's running on (dArkOS/ArkOS vs EmuDeck/Armada/ROCKNIX), installs
# the one pip dependency, pairs with your Homelab server, points the client at where that platform
# actually keeps ROMs/saves (they're laid out differently - see the --rom-root/--save-root notes
# below), adds a menu/desktop icon to control it, and turns on automatic background sync that
# survives a reboot. Re-running it is safe - it only overwrites what it itself wrote last time.
#
# Override anything it would otherwise guess:
#   sh install.sh --platform darkos|armada --rom-root /path --save-root /path --save-glob 'pat' [...]
#                 --server https://... --password '...' --user admin
#                 --tailscale   also install Tailscale (games then sync from anywhere over your own tailnet,
#                               never through the public tunnel); prints a login link the first time
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${PYTHON:-python3}"
CLIENT="$HERE/retro-sync-client.py"
log() { echo "==> $*"; }
warn() { echo "!!  $*" >&2; }

PLATFORM="" ROM_ROOT="" SAVE_ROOT="" SERVER="" PASSWORD="" WORDS="" WEBUSER="admin" TAILSCALE=0
SAVE_GLOBS=""
CODE=""
while [ $# -gt 0 ]; do
    case "$1" in
        --platform) PLATFORM="$2"; shift 2 ;;
        --rom-root) ROM_ROOT="$2"; shift 2 ;;
        --save-root) SAVE_ROOT="$2"; shift 2 ;;
        --save-glob) SAVE_GLOBS="$SAVE_GLOBS $2"; shift 2 ;;
        --server) SERVER="$2"; shift 2 ;;
        --password) PASSWORD="$2"; shift 2 ;;
        --user) WEBUSER="$2"; shift 2 ;;
        --code) CODE="$2"; shift 2 ;;     # the 8-digit code (agent.py pair --code, or the phone); --server optional
        --words) WORDS="$2"; shift 2 ;;   # the five words `agent.py pair` prints (10 min, one use); needs --server
        --tailscale) TAILSCALE=1; shift ;;
        *) warn "unknown option: $1"; exit 1 ;;
    esac
done

# ---------------------------------------------------------------------------- 1+2. find the platform, and
# where ROMs/saves really live, by looking near wherever you put this retro/ folder first (people
# usually drop it right beside their ROM library - same SD card, same folder), then the home folder,
# then any mounted SD card / USB drive - both the "<user>/<label>" convention (udisks2 on a desktop
# session) and the plain "<label>" convention (no per-user folder, seen on some Plasma Mobile/Armada
# builds) under /run/media and /media, plus Android-style /storage/<id>. EmuDeck's own "Emulation"
# folder is the Armada/EmuDeck marker; ArkOS's "roms2" (or a "roms" folder that has a sibling "bios"
# folder, so a random unrelated "roms" elsewhere doesn't false-match) is the dArkOS marker.
EMU_BASE="" ARK_BASE=""
for _b in "$HERE/.." "$HERE/../.." "$HOME" /run/media/* /run/media/*/* /media/* /media/*/* /storage/emulated/0 /storage/*; do
    [ -d "$_b" ] || continue
    _b="$(cd "$_b" 2>/dev/null && pwd)" || continue  # canonicalize for clean log/config paths; skip
    [ -n "$_b" ] || continue                          # anything we can't even enter (e.g. lost+found)
    [ -z "$EMU_BASE" ] && [ -d "$_b/Emulation" ] && EMU_BASE="$_b/Emulation"
    [ -z "$ARK_BASE" ] && [ -d "$_b/roms2" ] && ARK_BASE="$_b/roms2"
    [ -z "$ARK_BASE" ] && [ -d "$_b/roms" ] && [ -d "$_b/bios" ] && ARK_BASE="$_b/roms"
done

if [ -z "$PLATFORM" ]; then
    if [ -n "$EMU_BASE" ]; then
        PLATFORM="armada"
    elif [ -n "$ARK_BASE" ] || [ -d /roms2 ] || [ -d /roms ]; then
        PLATFORM="darkos"
    elif [ -n "${XDG_CURRENT_DESKTOP:-}" ] && echo "${XDG_CURRENT_DESKTOP:-}" | grep -qi plasma; then
        PLATFORM="armada"
    else
        warn "couldn't find an EmuDeck 'Emulation' folder or an ArkOS 'roms2'/'roms' folder nearby, in your"
        warn "home folder, or on any mounted SD card/USB drive."
        warn "re-run with: sh install.sh --platform darkos|armada --rom-root /path --save-root /path"
        exit 1
    fi
fi
log "platform: $PLATFORM"
[ -n "$EMU_BASE" ] && log "found EmuDeck's Emulation folder at $EMU_BASE"
[ -n "$ARK_BASE" ] && log "found an ArkOS-style ROM folder at $ARK_BASE"

# dArkOS/ArkOS: RetroArch saves/states sit INSIDE each system folder, right beside the rom itself -
# e.g. /roms2/gba/Pokemon.srm next to /roms2/gba/Pokemon.gba. So rom_root IS the save_root there.
# EmuDeck/Armada: all RetroArch saves live centrally under Emulation/saves/retroarch/{saves,states}/
# (flat, by rom basename, not split per system) - a completely different shape from dArkOS.
# Confirmed from EmuDeck's own docs + dArkOS/R36S community guides, not from this project's own
# testing on real hardware - if your build differs, override with --rom-root/--save-root/--save-glob.
if [ "$PLATFORM" = "darkos" ]; then
    [ -z "$ROM_ROOT" ] && ROM_ROOT="${ARK_BASE:-$([ -d /roms2 ] && echo /roms2 || echo /roms)}"
    [ -z "$SAVE_ROOT" ] && SAVE_ROOT="$ROM_ROOT"
    # 2026-12-17: RetroArch on dArkOS also writes numbered slots (X.state1..9) and X.state.auto - "*.state" alone missed them
    # *.state*.png = RetroArch's screenshot of each save state (shown when picking a save version in the app)
    [ -z "$SAVE_GLOBS" ] && SAVE_GLOBS="*/*.srm */*.sav */*.state */*.state[0-9] */*.state.auto */*.state*.png"
    PORTS_DIR="$ROM_ROOT/ports"
else
    [ -z "$ROM_ROOT" ] && ROM_ROOT="${EMU_BASE:-$HOME/Emulation}/roms"
    [ -z "$SAVE_ROOT" ] && SAVE_ROOT="${EMU_BASE:-$HOME/Emulation}/saves/retroarch"
    [ -z "$SAVE_GLOBS" ] && SAVE_GLOBS="saves/*.srm saves/*.sav states/*.state"
fi
log "rom-root:  $ROM_ROOT"
log "save-root: $SAVE_ROOT"
log "save-glob: $SAVE_GLOBS"
mkdir -p "$ROM_ROOT" "$SAVE_ROOT" 2>/dev/null || true

# ---------------------------------------------------------------------------- 3. pip dependencies
# Some slimmed-down builds (Armada's included) ship python3 with no pip module at all, not even
# ensurepip's bundled copy - try progressively heavier fallbacks before giving up, for each package.
ensure_pip_package() {
    pkg="$1" rpm="$2" buildtool="$3" pippkg="${4:-$1}"  # pippkg: the pip/PyPI name, if it differs from the import name
    "$PY" -c "import $pkg" 2>/dev/null && return 0
    log "installing the '$pippkg' package..."
    # If the thing a from-source build would need isn't even on this box, don't waste minutes
    # downloading and failing a doomed compile (pygame on an image-based ARM build, most likely) -
    # go straight to the system package, which on most distros ships pre-built.
    if [ -z "$buildtool" ] || command -v "$buildtool" >/dev/null 2>&1; then
        if "$PY" -m pip install --user "$pippkg" 2>/dev/null \
            || "$PY" -m pip install "$pippkg" 2>/dev/null \
            || { "$PY" -m ensurepip --user >/dev/null 2>&1 && "$PY" -m pip install --user "$pippkg" 2>/dev/null; } \
            || { command -v pip3 >/dev/null 2>&1 && pip3 install --user "$pippkg" 2>/dev/null; } \
            || { command -v pip >/dev/null 2>&1 && pip install --user "$pippkg" 2>/dev/null; }; then
            return 0
        fi
    else
        warn "no '$buildtool' here, so pip would have to fail a long doomed build of '$pkg' from source - skipping straight to the system package."
    fi
    # pip (or the compiler it would need) isn't going to get there alone - try the actual OS package,
    # which ships pre-built on every platform seen so far, instead of just printing the command.
    if command -v rpm-ostree >/dev/null 2>&1; then
        warn "this is an rpm-ostree (Fedora bootc) system - requesting the layered package now (needs your sudo password)..."
        if sudo rpm-ostree install -y python3-pip "$rpm"; then
            warn "'$rpm' is queued. A layered package only takes effect after a REBOOT - reboot, then re-run this script."
        else
            # The single most common reason this fails is the OS partition running low on space
            # (rpm-ostree refuses rather than risk a half-written deployment) - `cleanup -m` only
            # prunes old rollback/deployment history and cached packages, never your games or saves,
            # so it's always safe to try once before giving up.
            warn "that failed - often just low free space on the OS partition. Trying 'rpm-ostree cleanup -m' (removes old rollback data only, never your games/saves) and retrying once..."
            sudo rpm-ostree cleanup -m
            if sudo rpm-ostree install -y python3-pip "$rpm"; then
                warn "'$rpm' is queued. A layered package only takes effect after a REBOOT - reboot, then re-run this script."
            else
                warn "still couldn't queue it. Check free space on the OS partition yourself: df -h /"
                warn "then run by hand: sudo rpm-ostree install python3-pip $rpm"
            fi
        fi
        return 1
    elif command -v dnf >/dev/null 2>&1; then
        warn "installing the system package now (needs your sudo password): sudo dnf install -y python3-pip $rpm"
        if sudo dnf install -y python3-pip "$rpm"; then
            "$PY" -c "import $pkg" 2>/dev/null && { log "'$pkg' is importable now - continuing."; return 0; }
            warn "the package installed but '$pkg' still isn't importable for $PY - check the package name matches your $PY."
        else
            warn "couldn't install it automatically - run by hand: sudo dnf install python3-pip $rpm"
        fi
        return 1
    elif command -v apt-get >/dev/null 2>&1; then
        # 2026-12-17: Debian-based dArkOS/ArkOS (trixie) refuses `pip install` system-wide (PEP 668), and has
        # no compiler for pygame - but Debian ships both as pre-built packages with the same names.
        warn "installing the system package now (may ask for your sudo password - 'ark' by default): sudo apt-get install -y $rpm"
        if sudo -n apt-get install -y "$rpm" 2>/dev/null || { sudo apt-get update && sudo apt-get install -y "$rpm"; }; then
            "$PY" -c "import $pkg" 2>/dev/null && { log "'$pkg' is importable now - continuing."; return 0; }
            warn "the package installed but '$pkg' still isn't importable for $PY."
        else
            warn "couldn't install it automatically - run by hand: sudo apt-get update && sudo apt-get install -y $rpm"
        fi
        return 1
    fi
    warn "install '$pkg' for $PY by hand (your system's package manager, or a working pip), then re-run this script."
    return 1
}
ensure_pip_package cryptography python3-cryptography cargo || exit 1
# pygame (the graphical app) is optional - the plain text menu still works without it, so a missing
# display toolkit on a headless/minimal build doesn't block pairing/sync from working at all.
if ensure_pip_package pygame python3-pygame sdl2-config pygame-ce; then
    HAVE_GUI=1
else
    warn "continuing without the graphical app - 'retro-sync-client.py menu' (plain text) still works."
    HAVE_GUI=0
fi

# ---------------------------------------------------------------------------- 4. pair, if not already
if ! "$PY" -c "import json,sys; sys.exit(0 if json.load(open('$HERE/retro-sync-state.json')).get('token') else 1)" 2>/dev/null; then
  if [ -n "$CODE" ]; then
    log "pairing with the 8-digit code ..."
    "$PY" "$CLIENT" pair-code --code "$CODE" --lan "${SERVER:-auto}"
  elif [ -z "$SERVER$WORDS$PASSWORD" ] && ! [ -t 0 ]; then
    log "not paired yet - open Ports > Homelab Retro and type the 8-digit code there"
  else
    if [ -z "$SERVER" ]; then
        printf 'Homelab server address (e.g. https://your-tunnel.trycloudflare.com or http://192.168.1.50:8791): '
        read -r SERVER
    fi
    if [ -z "$PASSWORD" ] && [ -z "$WORDS" ]; then
        printf 'Homelab web password: '
        stty -echo 2>/dev/null || true
        read -r PASSWORD
        stty echo 2>/dev/null || true
        echo
    fi
    log "pairing with $SERVER ..."
    if [ -n "$WORDS" ]; then
        "$PY" "$CLIENT" pair --lan "$SERVER" --words "$WORDS"
    else
        "$PY" "$CLIENT" pair-password --server "$SERVER" --password "$PASSWORD" --user "$WEBUSER"
    fi
  fi
else
    log "already paired - skipping (delete retro-sync-state.json to re-pair)"
fi

# ---------------------------------------------------------------------------- 5. save the resolved paths
# shellcheck disable=SC2086
"$PY" "$CLIENT" config --platform "$PLATFORM" --rom-root "$ROM_ROOT" --save-root "$SAVE_ROOT" --save-glob $SAVE_GLOBS

# ---------------------------------------------------------------------------- 6. a menu/desktop icon to control it
# The graphical app (retro-gui.py) when pygame installed fine, otherwise the plain text menu -
# either way it's the SAME retro-sync-client.py underneath, so pairing/sync/settings never disagree.
if [ "$HAVE_GUI" = "1" ]; then
    LAUNCH_DARKOS="\"$PY\" retro-gui.py --fullscreen"
    LAUNCH_ARMADA="$PY \"$HERE/retro-gui.py\" "   # 2026-12-18: a big resizable window (F11 / Start+Select = full screen)
else
    LAUNCH_DARKOS="\"$PY\" retro-sync-client.py menu"
    LAUNCH_ARMADA="$PY \"$CLIENT\" menu"
fi
if [ "$PLATFORM" = "darkos" ]; then
    mkdir -p "$PORTS_DIR"
    # 2026-12-17: the app (retro-gui.py, phone-app look) - or, without pygame, the `dialog` D-pad menu (retro-tui.py)
    if [ "$HAVE_GUI" != "1" ]; then
        command -v dialog >/dev/null 2>&1 || { sudo -n apt-get install -y dialog 2>/dev/null || sudo apt-get install -y dialog; } \
            || warn "couldn't install 'dialog' - the text menu needs it: sudo apt-get install -y dialog"
    fi
    if [ -f "$HERE/ports/Homelab Retro.sh" ]; then
        sed "s|@HERE@|$HERE|" "$HERE/ports/Homelab Retro.sh" > "$PORTS_DIR/Homelab Retro.sh"
        # the same entry in Options > Tools on dArkOS / ArkOS
        [ -d /opt/system/Tools ] && cp "$PORTS_DIR/Homelab Retro.sh" "/opt/system/Tools/Homelab Retro.sh" 2>/dev/null && chmod +x "/opt/system/Tools/Homelab Retro.sh" 2>/dev/null
    else
        cat > "$PORTS_DIR/Homelab Retro.sh" <<EOF
#!/usr/bin/env bash
cd "$HERE"
$LAUNCH_DARKOS
EOF
    fi
    chmod +x "$PORTS_DIR/Homelab Retro.sh"
    log "added a 'Homelab Retro' entry under Ports - it'll show up next time EmulationStation rescans"
    log "(if it doesn't appear, your build may list ports from a different folder - check for a 'ports' system under $ROM_ROOT)"
else
    APPS_DIR="$HOME/.local/share/applications"
    mkdir -p "$APPS_DIR"
    cat > "$APPS_DIR/homelab-retro.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Homelab Retro
Comment=Sync ROMs, saves and configs with your Homelab server
Exec=$LAUNCH_ARMADA
Icon=utilities-terminal
Terminal=$([ "$HAVE_GUI" = "1" ] && echo false || echo true)
Categories=Game;
EOF
    log "added a 'Homelab Retro' desktop app in the applications menu"
    log "(KDE's menu cache can take a moment, or a logout/login, to pick up a brand-new .desktop file)"
fi

# ---------------------------------------------------------------------------- 7. background sync, on at boot
if [ "$PLATFORM" = "darkos" ]; then
    chmod +x "$HERE/retro-sync.sh" 2>/dev/null || true
    CRON_LINE="*/20 * * * * $HERE/retro-sync.sh >> $HERE/retro-sync.log 2>&1"
    # 2026-12-17: a small background watcher syncs the saves a few seconds after a game closes and right after the
    # handheld wakes up (it also puts the clock back to the last known time at boot - this board has no RTC)
    WATCH_LINE="@reboot sleep 20 && cd $HERE && \"$PY\" retro-sync-client.py watch >> $HERE/retro-watch.log 2>&1"
    # 2026-12-17: under `set -e` the old one-liner died when grep -v had nothing left (exit 1) and installed an EMPTY crontab
    CT=$(mktemp)
    { crontab -l 2>/dev/null | grep -v "retro-sync.sh" | grep -v "retro-sync-client.py watch" || true ; echo "$CRON_LINE" ; echo "$WATCH_LINE" ; } > "$CT"
    crontab "$CT" || warn "couldn't install the cron lines"
    rm -f "$CT"
    crontab -l 2>/dev/null | grep -q "retro-sync.sh" || warn "cron lines missing after install - check 'crontab -l'"
    pgrep -f "retro-sync-client.py watch" >/dev/null 2>&1 || ( cd "$HERE" && nohup "$PY" retro-sync-client.py watch >> "$HERE/retro-watch.log" 2>&1 & )
    # Two root helpers, each allowed through sudo without a password and nothing else: set the clock (the client
    # only ever passes the server's time) and keep the handheld awake while a game downloads.
    if [ ! -x /usr/local/bin/homelab-setclock ] || [ ! -f /etc/sudoers.d/homelab-retro ]; then
        log "adding the clock + stay-awake helpers (asks for the sudo password once - 'ark' by default)"
        TMPD=$(mktemp -d)
        cat > "$TMPD/setclock" <<'EOS'
#!/bin/sh
# Homelab Retro: set the clock from the Homelab's time (this board has no battery-backed clock). Seconds only.
case "$1" in ''|*[!0-9]*) echo "usage: homelab-setclock <unix-seconds>" >&2; exit 2 ;; esac
[ "$1" -gt 1700000000 ] || exit 2
exec /bin/date -s "@$1"
EOS
        cat > "$TMPD/keepawake" <<'EOS'
#!/bin/sh
# Homelab Retro: block sleep while a game moves. One number (seconds, max 4 h); the caller kills it when done.
N="${1:-3600}"; case "$N" in *[!0-9]*) exit 2 ;; esac; [ "$N" -le 14400 ] || N=14400
exec systemd-inhibit --what=sleep:idle:handle-lid-switch --who=homelab-retro --why="moving a game" --mode=block sleep "$N"
EOS
        echo "$(whoami) ALL=(root) NOPASSWD: /usr/local/bin/homelab-setclock, /usr/local/bin/homelab-keepawake" > "$TMPD/sudoers"
        if sudo install -m 755 -o root -g root "$TMPD/setclock" /usr/local/bin/homelab-setclock \
           && sudo install -m 755 -o root -g root "$TMPD/keepawake" /usr/local/bin/homelab-keepawake \
           && sudo "$(command -v visudo || echo /usr/sbin/visudo)" -cf "$TMPD/sudoers" >/dev/null && sudo install -m 440 -o root -g root "$TMPD/sudoers" /etc/sudoers.d/homelab-retro; then
            log "helpers installed"
        else
            warn "couldn't add the helpers - the clock fix and stay-awake won't work until you run this again"
        fi
        rm -rf "$TMPD"
    fi
    log "cron installed - syncs every 20 min, including right after boot (cron itself starts at boot on this firmware)"
else
    UNIT_DIR="$HOME/.config/systemd/user"
    mkdir -p "$UNIT_DIR"
    sed "s|%h/homelab-retro|$HERE|g; s|ExecStart=/usr/bin/python3|ExecStart=$PY|" \
        "$HERE/homelab-retro-sync.service" > "$UNIT_DIR/homelab-retro-sync.service"
    cp "$HERE/homelab-retro-sync.timer" "$UNIT_DIR/homelab-retro-sync.timer"
    systemctl --user daemon-reload
    systemctl --user enable --now homelab-retro-sync.timer
    # A user timer only starts at boot if the user's systemd instance is allowed to run without an
    # active login session - without this, sync would silently wait until you log in to the desktop.
    if command -v loginctl >/dev/null 2>&1; then
        loginctl enable-linger "$(whoami)" 2>/dev/null || warn "couldn't enable-linger (needs sudo on some builds) - run: sudo loginctl enable-linger $(whoami)"
    fi
    log "systemd timer installed and enabled - syncs every 20 min, including at boot before any login"
    # 2026-12-17 (Retroid R6 / Armada): the same watcher as on dArkOS - saves sync a few seconds after a game closes
    cat > "$UNIT_DIR/homelab-retro-watch.service" <<EOF
[Unit]
Description=Homelab Retro - sync saves when a game closes or the handheld wakes

[Service]
WorkingDirectory=$HERE
ExecStart=$PY $HERE/retro-sync-client.py watch
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now homelab-retro-watch.service || warn "couldn't start the save watcher - the 20-minute timer still syncs"
fi

# ---------------------------------------------------------------------------- 7b. device helper (2026-12-17)
# One root helper for the app's device settings - performance profile, brightness, Wi-Fi power save, "stick to the
# nearest mesh node", Bluetooth fallback, power off for the sleep timer. It accepts only these, with checked values;
# sudoers allows only this exact program. Installed once (asks for the sudo password once); later runs skip it.
# image-based systems (Armada, SteamOS-like) keep /usr read-only: the helper goes under /etc there
DEVCTL_DIR=/usr/local/bin
if command -v rpm-ostree >/dev/null 2>&1 || [ -f /run/ostree-booted ] || ! sudo test -w /usr/local/bin 2>/dev/null; then
    DEVCTL_DIR=/etc/homelab-retro
fi
if [ ! -x "$DEVCTL_DIR/homelab-devctl" ] || [ ! -f /etc/sudoers.d/homelab-retro-devctl ] \
   || ! grep -q 'wifi-connect' "$DEVCTL_DIR/homelab-devctl" 2>/dev/null \
   || { ! grep -q 'wifi-strength' "$DEVCTL_DIR/homelab-devctl" && sudo -n true 2>/dev/null; }; then   # an older helper
    log "adding the device-settings helper (asks for the sudo password once)"
    TMPD=$(mktemp -d)
    cat > "$TMPD/devctl" <<'EOS'
#!/bin/sh
# Homelab Retro device settings. Fixed commands and checked values only.
MAC_RE='^([0-9A-Fa-f][0-9A-Fa-f]:){5}[0-9A-Fa-f][0-9A-Fa-f]$'
case "$1" in
  governor)
    case "$2" in powersave|ondemand|schedutil|performance|conservative|interactive) ;; *) exit 2 ;; esac
    ok=1
    for f in /sys/devices/system/cpu/cpufreq/policy*/scaling_governor; do
      [ -w "$f" ] || continue
      grep -qw "$2" "$(dirname "$f")/scaling_available_governors" 2>/dev/null && echo "$2" > "$f" && ok=0
    done
    exit $ok ;;
  brightness)
    case "$2" in ''|*[!0-9]*) exit 2 ;; esac; [ "$2" -le 100 ] || exit 2
    for d in /sys/class/backlight/*; do
      m=$(cat "$d/max_brightness"); v=$(( m * $2 / 100 )); [ "$v" -ge 1 ] || v=1; echo "$v" > "$d/brightness"
    done ;;
  wifi-powersave)
    case "$2" in on|off) ;; *) exit 2 ;; esac
    for i in /sys/class/net/*; do [ -d "$i/wireless" ] && iw dev "$(basename "$i")" set power_save "$2"; done ;;
  wifi-strength)
    case "$2" in full) set -- "$1" auto ;; medium) set -- "$1" fixed 1300 ;; low) set -- "$1" fixed 700 ;; *) exit 2 ;; esac
    shift
    for i in /sys/class/net/*; do [ -d "$i/wireless" ] && iw dev "$(basename "$i")" set txpower "$@"; done ;;
  bssid)
    c=$(nmcli -t -f NAME,TYPE connection show --active | awk -F: '$2=="802-11-wireless"{print $1; exit}')
    [ -n "$c" ] || exit 3
    f=$(nmcli -g connection.filename connection show "$c" 2>/dev/null || true)
    [ -n "$f" ] && [ -f "$f" ] && [ ! -f "$f.bak" ] && cp -p "$f" "$f.bak"
    if [ "$2" = off ]; then nmcli connection modify "$c" 802-11-wireless.bssid ""
    else echo "$2" | grep -Eq "$MAC_RE" || exit 2; nmcli connection modify "$c" 802-11-wireless.bssid "$2"; fi
    nmcli connection up "$c" >/dev/null ;;
  bt)
    case "$2" in
      power|pairable) case "$3" in on|off) exec bluetoothctl "$2" "$3" ;; esac ;;
      pair|trust|connect|disconnect|remove|info) echo "$3" | grep -Eq "$MAC_RE" && exec bluetoothctl "$2" "$3" ;;
      devices|show) exec bluetoothctl "$2" ;;
      --timeout) [ "$3" = 12 ] && [ "$4" = scan ] && [ "$5" = on ] && exec bluetoothctl --timeout 12 scan on ;;
    esac
    exit 2 ;;
  wifi-connect|wifi-forget)
    # 2026-12-18: join / forget a network from the app. The SSID is checked (1-32 bytes, no control characters);
    # the password comes on stdin (never on a command line) and goes straight to nmcli's own prompt.
    n=$(printf '%s' "$2" | wc -c)
    { [ "$n" -ge 1 ] && [ "$n" -le 32 ]; } || exit 2
    printf '%s' "$2" | LC_ALL=C grep -q '[[:cntrl:]]' && exit 2
    if [ "$1" = wifi-forget ]; then exec nmcli connection delete id "$2"; fi
    case "$3" in
      new)  nmcli connection delete id "$2" >/dev/null 2>&1; exec nmcli --ask dev wifi connect "$2" ;;
      *)    nmcli connection up id "$2" 2>/dev/null || exec nmcli dev wifi connect "$2" ;;
    esac ;;
  poweroff) exec systemctl poweroff ;;
  *) echo "usage: homelab-devctl governor|brightness|wifi-powersave|wifi-strength|bssid|bt|wifi-connect|wifi-forget|poweroff ..." >&2; exit 2 ;;
esac
EOS
    echo "$(whoami) ALL=(root) NOPASSWD: $DEVCTL_DIR/homelab-devctl" > "$TMPD/sudoers"
    if sudo install -d -m 755 -o root -g root "$DEVCTL_DIR" && sudo install -m 755 -o root -g root "$TMPD/devctl" "$DEVCTL_DIR/homelab-devctl" \
       && sudo "$(command -v visudo || echo /usr/sbin/visudo)" -cf "$TMPD/sudoers" >/dev/null \
       && sudo install -m 440 -o root -g root "$TMPD/sudoers" /etc/sudoers.d/homelab-retro-devctl; then
        log "device helper installed"
    else
        warn "couldn't add the device helper - profile, brightness and Wi-Fi settings stay read-only until you run this again"
    fi
    rm -rf "$TMPD"
fi

# ---------------------------------------------------------------------------- 8. Tailscale (optional, --tailscale)
# Lets games and saves sync with the Homelab from anywhere over your own tailnet (peer to peer, encrypted) -
# ROMs never use the public tunnel. Armada (Fedora-based): official install script (adds Tailscale's repo);
# dArkOS (Ubuntu/Debian-based) the same script works. Needs sudo once.
if [ "$TAILSCALE" = 1 ]; then
    if ! command -v tailscale >/dev/null 2>&1; then
        log "installing Tailscale"
        if command -v rpm-ostree >/dev/null 2>&1 && [ -f /run/ostree-booted ]; then
            # image-based Fedora (Atomic/Bazzite style): layer the package, applied at the next reboot
            curl -fsSL https://pkgs.tailscale.com/stable/fedora/tailscale.repo | sudo tee /etc/yum.repos.d/tailscale.repo >/dev/null
            sudo rpm-ostree install -y tailscale && warn "Tailscale is installed for the NEXT reboot: reboot, then run this script again with --tailscale"
        else
            curl -fsSL https://tailscale.com/install.sh | sh || warn "Tailscale install failed - see https://tailscale.com/download/linux"
        fi
    fi
    if command -v tailscale >/dev/null 2>&1; then
        sudo systemctl enable --now tailscaled 2>/dev/null || true
        if tailscale status >/dev/null 2>&1; then
            log "Tailscale is connected: $(tailscale ip -4 2>/dev/null | head -1)"
        else
            log "Tailscale: open the link it prints and sign in with the SAME account as the Homelab server"
            sudo tailscale up --hostname "$(hostname)" --accept-dns=false --timeout 120s || warn "tailscale up did not finish - run: sudo tailscale up"
        fi
        # the client learns the server's Tailscale address by itself on its next sync (GET /v1/net)
    fi
fi

echo
log "done. Run '$PY $CLIENT sync' now to test it immediately."
