#!/usr/bin/env bash
# Homelab: turn this Ubuntu / Debian machine into your Homelab server.
#
#   bash install-everything.sh            (a menu asks which optional parts you want)
#   bash install-everything.sh --help     (all options)
#
# Two ways it works, picked by itself:
#   RESTORE  the pack has seed/fleet.hlfe (made on an old server with `agent.py export-seed`): this machine
#            becomes that server again - same name, accounts, passwords, keys; paired devices keep working.
#   FRESH    no seed/: a new server. The agent's own installer asks a few things (away-from-home tunnel,
#            web password); this script asks the rest once (first-run wizard -> ~/.config/homelab/install.conf).
#
# Then the optional parts (each one on its own, all safe to run again - existing settings and passwords are kept):
#   network        Wake-on-LAN also in netplan          ethernet-only  Wi-Fi off in netplan
#   desktop        virtual screen + Xfce + x11vnc       penmount       auto-mount the backup USB drive
#   ollama         local AI with a memory cap           claude         Claude Code Remote Control services
#   clamav         virus scanner                        tailscale      Tailscale VPN (in Docker when possible)
#   kicad          KiCad 10                             devtools       JDK, Node, PlatformIO, arduino-cli, ...
#   adguard immich paperless qbittorrent jellyfin homeassistant forgejo   Docker services (new passwords made
#   mqtt (Mosquitto broker)  ring (Ring cameras via ring-mqtt, needs mqtt)  arr (Prowlarr + Radarr, needs qbittorrent)
#   kiwix (offline Wikipedia & co. on :8288)  vault (offline knowledge downloader, weekly)  safebox (folder kept on 2 drives)
#   convert (file converter tools: LibreOffice, ghostscript, qpdf, pandoc)  firefox (Mozilla .deb, for the desktop/remote browser)
#   thumbs (photo preview pre-maker)  lora (Meshtastic radio on USB -> mesh hub)  powercap (CPU limit, ~25 W server)
#   vpn (download apps behind free Cloudflare WARP via Gluetun, needs arr)  samba (network drives Homelab/Public/SafeBox)
#   vm (unattended Linux VM: QEMU + a Debian cloud image + cloud-init; GUI on VNC, network on loopback, WebUI check)
#                  here, written to ~/services/credentials.txt and ~/services/integrations.env, mode 600)
#
# Things it cannot download for you are listed by:  bash install-everything.sh --manual
set -euo pipefail
PACK="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/homelab"
KEEP_KEY=0; YES=0; MENU=ask; WIZARD=0
WITH=""; WITHOUT=""; ONLY=""; ALL=0; NONE=0
DOCKER_SET="adguard immich paperless qbittorrent jellyfin homeassistant forgejo mqtt ring arr kiwix vpn"
EXTRA_SET="vault safebox convert firefox thumbs lora powercap samba steam vm"
ALL_SET="network ethernet-only desktop penmount ollama claude clamav tailscale kicad devtools $EXTRA_SET $DOCKER_SET"
usage() {
  cat <<'EOF'
Options:
  --yes             ask nothing: use install.conf (or safe defaults) and its HL_COMPONENTS
  --menu            always show the menu of optional parts      --no-menu   never show it
  --only=a,b        install only these optional parts (plus the Homelab agent itself)
  --with=a,b        add parts to the chosen ones                --without=a,b   remove parts
  --all             every optional part                         --none          only the Homelab agent
  --services        all Docker services (same as --with=adguard,immich,...); --no-services removes them
  --ollama / --no-ollama                                         same, for Ollama
  --wizard          ask the first-run questions again (rewrites ~/.config/homelab/install.conf)
  --dest=DIR        install the agent somewhere other than ~/homelab
  --keep-key        RESTORE mode: leave seed/KEY.txt on the drive (to install on another machine too)
  --list            list the optional parts                     --manual    list manual downloads / owner steps
Parts: network ethernet-only desktop penmount ollama claude clamav tailscale kicad devtools
       adguard immich paperless qbittorrent jellyfin homeassistant forgejo mqtt ring arr kiwix vpn
       vault safebox convert firefox thumbs lora powercap samba steam vm
EOF
}
manual_list() {
  cat <<'EOF'
Things this installer can NOT do or fetch for you (do them by hand):
  - BIOS/UEFI: Wake-on-LAN ("Power On By PCI-E"), ErP off, VT-x / VT-d / SVM on, "Restore on AC power loss" = On.
  - Router: DNS -> this server (for AdGuard), a fixed DHCP address for this server.
  - Cloudflare named tunnel: make it in the Cloudflare dashboard, give the token to the agent installer;
    each public hostname must point at http://localhost:8791 (not a LAN address).
  - Tailscale: `sudo tailscale up` and log in with your own account.
  - Claude Code: run `claude` once and log in (the claude services need that).
  - Android SDK (only to build the apps): download "Command line tools only" from
    https://developer.android.com/studio#command-line-tools-only, unzip to ~/Android/Sdk/cmdline-tools/latest,
    then: sdkmanager "platform-tools" "platforms;android-36" "build-tools;36.0.0"
  - ESP-IDF (only for ESP32 firmware): git clone -b v5.5.1 --recursive https://github.com/espressif/esp-idf ~/esp/esp-idf
    && ~/esp/esp-idf/install.sh all
  - The phone / watch apps (APKs): build them from source or download a release; put them in the pack's apks/ folder.
  - Movies, music, books, photos: copy them yourself (~/Movies ~/Music ~/Books, photos into the Homelab cloud).
  - Google Home linking, Ring, ESP32 voice satellite, UPS (NUT): see docs/OWNER-TODO-GUIDE.md.
EOF
}
for arg in "$@"; do
  case "$arg" in
    --keep-key) KEEP_KEY=1 ;;
    --dest=*) DEST="${arg#--dest=}" ;;
    --yes|-y) YES=1 ;;
    --menu) MENU=yes ;;
    --no-menu) MENU=no ;;
    --wizard) WIZARD=1 ;;
    --only=*) ONLY="${arg#--only=}"; MENU=no ;;
    --with=*) WITH="$WITH ${arg#--with=}" ;;
    --without=*) WITHOUT="$WITHOUT ${arg#--without=}" ;;
    --all) ALL=1; MENU=no ;;
    --none) NONE=1; MENU=no ;;
    --services) WITH="$WITH $DOCKER_SET"; [ "$MENU" = ask ] && MENU=no ;;
    --no-services) WITHOUT="$WITHOUT $DOCKER_SET" ;;
    --ollama) WITH="$WITH ollama" ;;
    --no-ollama) WITHOUT="$WITHOUT ollama" ;;
    --list) echo "$ALL_SET" | tr ' ' '\n'; exit 0 ;;
    --manual) manual_list; exit 0 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $arg"; usage; exit 2 ;;
  esac
done
WITH="${WITH//,/ }"; WITHOUT="${WITHOUT//,/ }"; ONLY="${ONLY//,/ }"
bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32mok\033[0m  %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m   %s\n' "$*"; WARNINGS+=("$*"); }
die()  { printf '\n\033[31mStopped:\033[0m %s\n' "$*"; exit 1; }
# No download may hang for ever: give up when nothing connects, or when almost nothing arrives for a minute.
curl() { command curl --connect-timeout 20 --speed-limit 500 --speed-time 60 "$@"; }
WARNINGS=()
TODO=()      # owner steps collected on the way, printed at the end
todo() { TODO+=("$*"); }
[ "$(id -u)" -ne 0 ] || die "run this as your normal user, not root / sudo (it asks for sudo itself)."
USER="${USER:-$(id -un)}"; export USER   # not set under cron, `docker exec`, some sudo/su set-ups
INTERACTIVE=0; [ "$YES" = 0 ] && [ -t 0 ] && INTERACTIVE=1
# With nobody at the keyboard no package may stop to ask (tzdata, ...); sudo drops DEBIAN_FRONTEND, hence env.
sudo_apt() { if [ "$INTERACTIVE" = 1 ]; then sudo apt-get "$@"; else sudo env DEBIAN_FRONTEND=noninteractive apt-get "$@"; fi; }
asky() {  # asky "question" -> yes/no (no when nobody is at the keyboard)
  local a=""
  [ "$INTERACTIVE" = 1 ] || { echo no; return; }
  read -r -p "  $1 [y/N] " a </dev/tty || true
  case "$a" in [yY]*|[sS]*) echo yes ;; *) echo no ;; esac
}
askv() {  # askv VAR "question" default
  local a=""
  if [ "$INTERACTIVE" = 1 ]; then read -r -p "  $2 [${3}] " a </dev/tty || true; fi
  printf -v "$1" '%s' "${a:-$3}"
}
for s in $WITH $WITHOUT $ONLY; do case " $ALL_SET " in *" $s "*) ;; *) die "unknown part '$s' (see --list)";; esac; done

# ---------------------------------------------------------------------------------------------
# Settings: install.conf (pack, then ~/.config/homelab), else the first-run wizard, else defaults.
# ---------------------------------------------------------------------------------------------
USERCONF="$HOME/.config/homelab/install.conf"
HL_ADMIN_USER=""; HL_ADMIN_NAME=""; HL_ADMIN_EMAIL=""; HL_TZ=""; HL_COUNTRY="US"; HL_CURRENCY="USD"
HL_LAT=0; HL_LON=0; HL_VOICE_LANG=en; HL_PIPER_VOICE=en_US-lessac-medium; HL_WAKE_WORD=ok_nabu; HL_OCR_LANGS=eng
HL_COMPONENTS="network desktop penmount adguard immich paperless qbittorrent jellyfin"
HL_PEN_LABEL=""; HL_OLLAMA_MODEL=moondream; HL_OLLAMA_MEM_MAX=3G; HL_CLAUDE_MAIN_SESSION=""; HL_CLAUDE_WATCH_DIR=""
HL_IMMICH_LOW_CONCURRENCY=1
CONF=""
if [ "$WIZARD" = 0 ]; then
  for c in "$PACK/install.conf" "$USERCONF"; do [ -f "$c" ] && { CONF="$c"; break; }; done
fi
if [ -n "$CONF" ]; then
  # shellcheck disable=SC1090
  . <(sed 's/\r$//' "$CONF")
fi
detect_tz() { timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo UTC; }
wizard() {
  bold "First-run questions (saved to $USERCONF; Enter keeps the value in [brackets])"
  askv HL_ADMIN_USER "Login name for Jellyfin / Home Assistant / Forgejo (not 'admin'):" "${HL_ADMIN_USER:-$(id -un)}"
  askv HL_ADMIN_NAME "Your shown name:" "${HL_ADMIN_NAME:-$HL_ADMIN_USER}"
  askv HL_TZ "Time zone:" "${HL_TZ:-$(detect_tz)}"
  askv HL_COUNTRY "Country (2 letters):" "$HL_COUNTRY"
  askv HL_CURRENCY "Currency:" "$HL_CURRENCY"
  askv HL_LAT "Home latitude (0 = later):" "$HL_LAT"
  askv HL_LON "Home longitude (0 = later):" "$HL_LON"
  askv HL_VOICE_LANG "Voice assistant language (en, pt, de, fr, es, ...):" "$HL_VOICE_LANG"
  local v="$HL_PIPER_VOICE"
  case "$HL_VOICE_LANG" in pt) v=pt_PT-tugão-medium ;; de) v=de_DE-thorsten-medium ;; fr) v=fr_FR-siwis-medium ;;
    es) v=es_ES-davefx-medium ;; it) v=it_IT-paola-medium ;; nl) v=nl_NL-mls-medium ;; en) v=en_US-lessac-medium ;; esac
  askv HL_PIPER_VOICE "Spoken voice (piper):" "$v"
  local o="eng"
  case "$HL_VOICE_LANG" in pt) o=por+eng ;; de) o=deu+eng ;; fr) o=fra+eng ;; es) o=spa+eng ;; it) o=ita+eng ;; nl) o=nld+eng ;; esac
  askv HL_OCR_LANGS "Document text languages (tesseract codes):" "$o"
  askv HL_PEN_LABEL "Label of a USB backup drive to auto-mount (empty = none):" "$HL_PEN_LABEL"
  askv HL_CLAUDE_MAIN_SESSION "Claude Code session id to resume at boot (empty = none):" "$HL_CLAUDE_MAIN_SESSION"
  mkdir -p "$(dirname "$USERCONF")"
  { echo "# Written by install-everything.sh $(date +%F). Edit freely; see install.conf.example for the meaning."
    for k in HL_ADMIN_USER HL_ADMIN_NAME HL_ADMIN_EMAIL HL_TZ HL_COUNTRY HL_CURRENCY HL_LAT HL_LON HL_VOICE_LANG \
             HL_PIPER_VOICE HL_WAKE_WORD HL_OCR_LANGS HL_COMPONENTS HL_PEN_LABEL HL_OLLAMA_MODEL HL_OLLAMA_MEM_MAX \
             HL_CLAUDE_MAIN_SESSION HL_CLAUDE_WATCH_DIR HL_IMMICH_LOW_CONCURRENCY; do
      printf '%s=%q\n' "$k" "${!k}"
    done; } > "$USERCONF"
  CONF="$USERCONF"; ok "saved $USERCONF"
}
if [ -z "$CONF" ] && [ "$INTERACTIVE" = 1 ]; then wizard; fi
HL_ADMIN_USER="${HL_ADMIN_USER:-$(id -un)}"; HL_ADMIN_NAME="${HL_ADMIN_NAME:-$HL_ADMIN_USER}"
HL_ADMIN_EMAIL="${HL_ADMIN_EMAIL:-$HL_ADMIN_USER@homelab.local}"; HL_TZ="${HL_TZ:-$(detect_tz)}"
GIT_USER="$HL_ADMIN_USER"; [ "$GIT_USER" = admin ] && GIT_USER=gitadmin   # Forgejo reserves "admin"
OCR_EXTRA="$(echo "$HL_OCR_LANGS" | tr '+' '\n' | { grep -v '^eng$' || true; } | tr '\n' ' ' | sed 's/ *$//')"

# Which optional parts: install.conf's list, then the command line, then the menu.
if [ "$ALL" = 1 ]; then SEL="$ALL_SET"; elif [ "$NONE" = 1 ]; then SEL=""; elif [ -n "$ONLY" ]; then SEL="$ONLY"; else SEL="$HL_COMPONENTS"; fi
has() { case " $SEL " in *" $1 "*) return 0 ;; esac; return 1; }
for s in $WITH; do has "$s" || SEL="$SEL $s"; done
for s in $WITHOUT; do SEL=" $SEL "; SEL="${SEL// $s / }"; done
SEL="$(echo $SEL)"
if [ "$INTERACTIVE" = 1 ] && [ "$MENU" != no ]; then
  while :; do
    bold "Optional parts (numbers to switch on/off, Enter = go on)"
    i=0; for s in $ALL_SET; do i=$((i+1)); if has "$s"; then m="x"; else m=" "; fi; printf '   %2d [%s] %s\n' "$i" "$m" "$s"; done
    read -r -p "  > " pick </dev/tty || pick=""
    [ -z "$pick" ] && break
    for n in ${pick//,/ }; do
      s="$(echo $ALL_SET | tr ' ' '\n' | sed -n "${n}p")"; [ -n "$s" ] || continue
      if has "$s"; then SEL=" $SEL "; SEL="${SEL// $s / }"; SEL="$(echo $SEL)"; else SEL="$SEL $s"; fi
    done
  done
fi
echo "  Optional parts: ${SEL:-(none)}"

# ---------------------------------------------------------------------------------------------
# Mode and the pack's program
# ---------------------------------------------------------------------------------------------
SRC="$PACK/agent/agent"; [ -f "$SRC/agent.py" ] || SRC="$PACK/agent"
[ -f "$SRC/agent.py" ] && [ -f "$SRC/install.sh" ] || die "the program is not in $PACK/agent - is this the whole installer pack?"
SEED="$PACK/seed"; MODE=fresh; HAVE_KEY=0
if [ -f "$SEED/fleet.hlfe" ]; then
  MODE=restore; [ -s "$SEED/KEY.txt" ] && HAVE_KEY=1
  if [ "$HAVE_KEY" = 0 ] && [ ! -f "$DEST/agent/device-keys.json" ]; then
    die "$SEED/KEY.txt is missing (it is removed after a successful install). Build the pack again on the old server, or remove seed/ for a FRESH install."
  fi
fi
echo "  Mode: $MODE   Program from: $SRC   Installs to: $DEST"
sudo -v || die "sudo is needed for packages and services."
( while sleep 50; do sudo -n true 2>/dev/null || exit; done ) & SUDO_KEEP=$!
trap 'kill $SUDO_KEEP 2>/dev/null || true' EXIT

bold "1  Copying the program to $DEST"
mkdir -p "$DEST/agent"
# Not the pack's databases, logs or caches, and never a config.
(cd "$SRC" && tar --exclude='*.db' --exclude='*.log*' --exclude='__pycache__' --exclude='config.toml' \
    --exclude='*-token.txt' --exclude='venv' --exclude='.pytest_cache' -cf - .) | (cd "$DEST/agent" && tar -xf -)
for d in apks desktop pen docs tools; do
  from="$PACK/$d"; [ -d "$PACK/$d/$d" ] && from="$PACK/$d/$d"   # some packs nest desktop/desktop, pen/pen
  [ -d "$from" ] && { mkdir -p "$DEST/$d"; (cd "$from" && tar --exclude='.venv' --exclude='__pycache__' -cf - .) | (cd "$DEST/$d" && tar -xf -); }
done
# A Windows-formatted drive keeps neither Unix line ends nor the "executable" mark.
find "$DEST/agent" -maxdepth 1 -name '*.sh' -exec sed -i 's/\r$//' {} + -exec chmod +x {} +
ok "program copied"

bold "2  Installing the Homelab agent (packages, service, start at boot)"
cd "$DEST/agent"
if [ -f config.toml ]; then
  if [ "$INTERACTIVE" = 1 ]; then bash ./install.sh || warn "the agent installer's self-check reported a problem (see above)"
  else bash ./install.sh --yes || warn "the agent installer's self-check reported a problem (see above)"; fi
elif [ "$MODE" = fresh ] && [ "$INTERACTIVE" = 1 ]; then
  bash ./install.sh || warn "the agent installer's self-check reported a problem (see above)"
else
  bash ./install.sh --yes --tunnel=none || warn "the agent installer's self-check reported a problem (see above)"
fi
PY="$HOME/.venvs/homelab-agent/bin/python"
[ -x "$PY" ] && [ -f config.toml ] || die "the agent installer did not finish (no Python environment or no config). Is the internet connected? Fix that and run this again."
sudo_apt install -y ffmpeg restic curl jq openssl >/dev/null 2>&1 && ok "ffmpeg, restic, curl, jq, openssl" || warn "ffmpeg/restic/jq not installed"

if [ "$MODE" = restore ]; then
  bold "3  Restoring your server (identity, settings, accounts, data)"
  if [ "$HAVE_KEY" = 1 ]; then
    sudo systemctl stop homelab-agent.service homelab-tunnel.service 2>/dev/null || true
    "$PY" agent.py import-seed "$SEED" || die "the restore failed (see above). Nothing was removed from the drive; fix and run this again."
    chmod 600 config.toml 2>/dev/null || true
    ok "restored"
  else
    ok "KEY.txt is gone and this machine already has an identity - only the program was updated"
  fi
fi

# Adds a [section] to config.toml only when it is not there yet (never changes your own settings).
add_section() {  # add_section name "body lines"
  grep -Eq "^\[$1\]" config.toml && return 0
  printf '\n%s\n[%s]\n%s\n' "# Added by install-everything.sh $(date +%F)" "$1" "$2" >> config.toml
  ok "config.toml: [$1] added"
}
mkdir -p "$HOME/Movies" "$HOME/Music" "$HOME/Books"
add_section library "movies = [\"$HOME/Movies\"]
music = [\"$HOME/Music\"]
books = [\"$HOME/Books\"]"

bold "4  Starting the agent"
sudo systemctl restart homelab-tunnel.service 2>/dev/null || true
sudo systemctl restart homelab-agent.service || warn "could not restart homelab-agent"
PORT="$(sed -n 's/^port *= *\([0-9]*\).*/\1/p' config.toml | head -1)"; PORT="${PORT:-8791}"
UP=0
for _ in $(seq 1 45); do curl -s -o /dev/null "http://127.0.0.1:$PORT/lan/hello" && { UP=1; break; }; sleep 1; done
SUBNET="$(ip -o -f inet route show scope link 2>/dev/null | awk '$1 ~ /\// {print $1; exit}' || true)"
UFW=0; command -v ufw >/dev/null && sudo ufw status 2>/dev/null | grep -q "Status: active" && UFW=1
if [ "$UP" = 1 ]; then
  ok "the agent answers on port $PORT"
  [ "$UFW" = 1 ] && [ -n "$SUBNET" ] && sudo ufw allow from "$SUBNET" to any port "$PORT" proto tcp >/dev/null && ok "firewall: port $PORT open to $SUBNET"
else
  warn "the agent did not answer yet - look at: journalctl -u homelab-agent -n 50"
fi

if [ "$MODE" = restore ]; then
  if [ "$UP" = 1 ] && [ "$HAVE_KEY" = 1 ] && [ "$KEEP_KEY" = 0 ]; then
    if rm -f "$SEED/KEY.txt" 2>/dev/null && [ ! -e "$SEED/KEY.txt" ]; then ok "seed/KEY.txt removed - the drive alone can no longer rebuild your server"
    else warn "could not remove $SEED/KEY.txt (read-only drive?) - delete it yourself"; fi
  elif [ "$HAVE_KEY" = 1 ]; then
    warn "seed/KEY.txt is still on the drive - whoever holds the drive holds your server. Delete it when you are done."
  fi
fi
IP="$(ip -o -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' || true)"
IFACE="$(ip -o -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' || true)"
sudo loginctl enable-linger "$USER" >/dev/null 2>&1 || true   # user services keep running with nobody logged in
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
UNITS="$HOME/.config/systemd/user"; mkdir -p "$UNITS"
user_enable() { systemctl --user daemon-reload && systemctl --user enable --now "$@" >/dev/null 2>&1; }
retry() { local i; for i in 1 2 3 4 5 6 7 8; do "$@" && return 0; sleep 5; done; return 1; }  # the network may drop big downloads
wait_url() { local i; for i in $(seq 1 "${2:-120}"); do curl -s -o /dev/null -m 3 "$1" && return 0; sleep 2; done; return 1; }

# ---------------------------------------------------------------------------------------------
# System parts
# ---------------------------------------------------------------------------------------------
# netplan: a drop-in file (never edits the installer's own file); checked with `netplan generate` and
# removed again if netplan refuses it.
netplan_dropin() {  # netplan_dropin file "yaml"
  command -v netplan >/dev/null || { warn "no netplan on this machine - skipped"; return 1; }
  local f="/etc/netplan/$1" T; T="$(mktemp)"; printf '%s\n' "$2" > "$T"
  if sudo test -f "$f" && sudo cmp -s "$T" "$f"; then rm -f "$T"; ok "netplan: $1 already there"; return 0; fi
  sudo install -m 600 "$T" "$f"; rm -f "$T"
  if sudo netplan generate >/dev/null 2>&1; then sudo netplan apply >/dev/null 2>&1 || true; ok "netplan: $1 applied"
  else sudo rm -f "$f"; warn "netplan refused $1 - removed it again"; return 1; fi
}
setup_network() {
  [ -n "$IFACE" ] || { warn "network: no default network card found"; return 0; }
  case "$IFACE" in wl*) warn "network: the default connection is Wi-Fi ($IFACE) - Wake-on-LAN needs the cable"; return 0 ;; esac
  if sudo grep -qs "^ *$IFACE:" /etc/netplan/*.yaml; then
    netplan_dropin 60-homelab-wol.yaml "network:
  version: 2
  ethernets:
    $IFACE:
      wakeonlan: true" || true
  else
    ok "network: $IFACE is not named in netplan - Wake-on-LAN stays with homelab-wol.service (ethtool)"
  fi
  todo "BIOS: switch on Wake-on-LAN / 'Power On By PCI-E', ErP off (MAC of $IFACE: $(cat /sys/class/net/"$IFACE"/address 2>/dev/null))"
}
setup_ethernet_only() {
  local w; w="$(ls /sys/class/net 2>/dev/null | grep '^wl' | head -1)"
  [ -n "$w" ] || { ok "ethernet-only: no Wi-Fi card - nothing to do"; return 0; }
  case "$IFACE" in wl*) warn "ethernet-only: this machine is online over Wi-Fi now - plug in the cable first, then run again"; return 0 ;; esac
  if sudo grep -qs "^ *$w:" /etc/netplan/*.yaml; then
    netplan_dropin 61-homelab-ethernet-only.yaml "network:
  version: 2
  wifis:
    $w:
      optional: true
      activation-mode: off" || true
  else
    ok "ethernet-only: Wi-Fi $w is not configured in netplan (already off)"
  fi
}
setup_desktop() {
  sudo_apt install -y xvfb xfce4 xfce4-terminal x11vnc dbus-x11 >/dev/null 2>&1 || { warn "desktop: could not install xvfb/xfce4/x11vnc"; return 0; }
  mkdir -p "$HOME/.config/homelab"
  local PW
  PW="$(sed -n 's/^vnc_password *= *"\(.*\)".*/\1/p' "$DEST/agent/config.toml" | head -1)"
  [ -n "$PW" ] || PW="$(openssl rand -hex 4)"   # VNC passwords are 8 characters at most
  [ -s "$HOME/.config/homelab/vncpass" ] || { x11vnc -storepasswd "$PW" "$HOME/.config/homelab/vncpass" >/dev/null 2>&1; chmod 600 "$HOME/.config/homelab/vncpass"; }
  (cd "$DEST/agent" && add_section screen "vnc_port = 5900
vnc_password = \"$PW\"")
  cat > "$UNITS/homelab-xvfb.service" <<'EOF'
[Unit]
Description=Homelab virtual screen (works with no monitor attached)

[Service]
ExecStart=/usr/bin/Xvfb :10 -screen 0 1600x900x24 -nolisten tcp
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
  cat > "$UNITS/homelab-desktop.service" <<'EOF'
[Unit]
Description=Homelab desktop (Xfce on the virtual screen)
Requires=homelab-xvfb.service
After=homelab-xvfb.service

[Service]
Environment=DISPLAY=:10
ExecStartPre=/bin/sleep 2
ExecStart=/usr/bin/dbus-run-session /usr/bin/startxfce4
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
  cat > "$UNITS/homelab-x11vnc.service" <<'EOF'
[Unit]
Description=Homelab PC screen server (VNC, this computer only; the Homelab agent bridges it)
Requires=homelab-xvfb.service
After=homelab-xvfb.service homelab-desktop.service

[Service]
ExecStartPre=/bin/sleep 3
ExecStart=/usr/bin/x11vnc -display :10 -localhost -rfbport 5900 -rfbauth %h/.config/homelab/vncpass -forever -shared -noxdamage -o %h/.config/homelab/x11vnc.log
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
  user_enable homelab-xvfb.service homelab-desktop.service homelab-x11vnc.service \
    && ok "desktop: virtual screen :10 with Xfce, VNC on 127.0.0.1:5900 (the apps' PC screen)" \
    || warn "desktop: could not start - look at: systemctl --user status homelab-xvfb homelab-x11vnc"
}
setup_penmount() {
  [ -n "$HL_PEN_LABEL" ] || { warn "penmount: HL_PEN_LABEL is empty in install.conf - skipped"; return 0; }
  sudo_apt install -y udisks2 >/dev/null 2>&1 || true
  # udisks refuses a mount when nobody is logged in on the console (an unattended server): allow it for this user only
  sudo tee /etc/polkit-1/rules.d/50-homelab-udisks.rules >/dev/null <<EOF
// Homelab (install-everything.sh penmount): let $USER mount USB drives when nobody is logged in on the console
polkit.addRule(function(action, subject) {
    if (subject.user == "$USER" &&
        (action.id == "org.freedesktop.udisks2.filesystem-mount" ||
         action.id == "org.freedesktop.udisks2.filesystem-mount-other-seat")) {
        return polkit.Result.YES;
    }
});
EOF
  cat > "$UNITS/homelab-penmount.service" <<EOF
[Unit]
Description=Mount the $HL_PEN_LABEL drive (for the Homelab backup) if it is plugged in

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'if [ -e /dev/disk/by-label/$HL_PEN_LABEL ] && ! findmnt -S LABEL=$HL_PEN_LABEL >/dev/null; then /usr/bin/udisksctl mount -b /dev/disk/by-label/$HL_PEN_LABEL; fi'
EOF
  cat > "$UNITS/homelab-penmount.timer" <<EOF
[Unit]
Description=Check for the $HL_PEN_LABEL drive every 15 minutes (so the nightly backup finds it mounted)

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
EOF
  # An older install named it after the drive (<label>-mount.timer): keep only one.
  local old; old="$(echo "$HL_PEN_LABEL" | tr 'A-Z' 'a-z')-mount.timer"
  if [ -f "$UNITS/$old" ]; then ok "penmount: $old already does this (kept, new timer not started)"; return 0; fi
  user_enable homelab-penmount.timer && ok "penmount: $HL_PEN_LABEL is mounted under /run/media/$USER/$HL_PEN_LABEL when plugged in" \
    || warn "penmount: timer did not start"
}
setup_ollama() {
  local O="$HOME/.local/ollama" ARCH UNIT="$UNITS/ollama.service" T
  if command -v ollama >/dev/null 2>&1 && systemctl is-active --quiet ollama 2>/dev/null; then
    ok "ollama: already installed for the whole computer (kept, no memory cap added)"
  else
    if [ ! -x "$O/bin/ollama" ]; then
      case "$(uname -m)" in x86_64) ARCH=amd64 ;; aarch64|arm64) ARCH=arm64 ;; *) warn "ollama: unsupported processor $(uname -m)"; return 0 ;; esac
      sudo_apt install -y zstd >/dev/null 2>&1 || true
      T="$(mktemp -d)"; mkdir -p "$O"
      if retry curl -fsSL -o "$T/ollama.tar.zst" "https://ollama.com/download/ollama-linux-$ARCH.tar.zst" && tar --zstd -xf "$T/ollama.tar.zst" -C "$O"; then ok "ollama: program installed in $O"
      elif retry curl -fsSL -o "$T/ollama.tgz" "https://ollama.com/download/ollama-linux-$ARCH.tgz" && tar -xzf "$T/ollama.tgz" -C "$O"; then ok "ollama: program installed in $O"
      else rm -rf "$T"; warn "ollama: download failed - run this script again later (or download ollama-linux-$ARCH.tar.zst by hand and unpack it into $O)"; return 0; fi
      rm -rf "$T"
    fi
    [ -f "$UNIT" ] || cat > "$UNIT" <<'EOF'
[Unit]
Description=Ollama local AI (models in ~/.ollama/models; only this computer can reach it)
After=network-online.target

[Service]
ExecStart=%h/.local/ollama/bin/ollama serve
Environment=OLLAMA_HOST=127.0.0.1:11434
Environment=OLLAMA_KEEP_ALIVE=5m
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
    # Memory cap: on a 16 GB machine shared with Immich, Jellyfin, ... a model must not take it all.
    local MAXB HIGH; MAXB="$HL_OLLAMA_MEM_MAX"
    HIGH="$(numfmt --from=iec "$MAXB" 2>/dev/null | awk '{printf "%dM", $1*0.82/1048576}')"; [ -n "$HIGH" ] || HIGH=2500M
    mkdir -p "$UNIT.d"
    cat > "$UNIT.d/limits.conf" <<EOF
[Service]
MemoryHigh=$HIGH
MemoryMax=$MAXB
MemorySwapMax=256M
Environment=OLLAMA_MAX_LOADED_MODELS=1
Environment=OLLAMA_NUM_PARALLEL=1
EOF
    user_enable ollama.service && systemctl --user restart ollama.service \
      && ok "ollama: running (starts at boot), memory cap $MAXB" || { warn "ollama: could not start - look at: systemctl --user status ollama"; return 0; }
  fi
  wait_url http://127.0.0.1:11434/api/version 30 || { warn "ollama: not answering on port 11434"; return 0; }
  local OB; OB="$(command -v ollama || echo "$O/bin/ollama")"
  retry env OLLAMA_HOST=127.0.0.1:11434 "$OB" pull "$HL_OLLAMA_MODEL" >/dev/null 2>&1 && ok "ollama: model $HL_OLLAMA_MODEL ready" \
    || warn "ollama: could not download the model - try:  $OB pull $HL_OLLAMA_MODEL"
  (cd "$DEST/agent" && add_section local_ai "url = \"http://127.0.0.1:11434\"
model = \"$HL_OLLAMA_MODEL\"")
}
setup_claude() {
  sudo_apt install -y tmux >/dev/null 2>&1 || true
  local C; C="$(command -v claude || true)"
  if [ -z "$C" ]; then
    retry sh -c 'curl -fsSL https://claude.ai/install.sh | bash' >/dev/null 2>&1 || true
    C="$(command -v claude || ls "$HOME/.local/bin/claude" 2>/dev/null || true)"
  fi
  [ -n "$C" ] || { warn "claude: Claude Code is not installed and the download failed - see https://claude.com/claude-code"; return 0; }
  [ -f "$HOME/.claude/.credentials.json" ] || [ -f "$HOME/.claude.json" ] || todo "Claude Code: run 'claude' once in a terminal and log in, then: systemctl --user restart claude-remote"
  mkdir -p "$HOME/projects"
  cat > "$UNITS/claude-remote.service" <<EOF
[Unit]
Description=Claude Code Remote Control (start/resume Claude Code sessions from claude.ai/code or the Claude app)
After=network-online.target

[Service]
Type=forking
WorkingDirectory=%h/projects
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/tmux new-session -d -s claude-remote '$C remote-control --name $(hostname); echo "remote-control exited: \$?"; sleep 30'
ExecStop=/usr/bin/tmux kill-session -t claude-remote
Restart=always
RestartSec=20

[Install]
WantedBy=default.target
EOF
  # Claude in the background: `cbg new|last|<session id>|ls` (and the phone app's Claude buttons) start Claude as the
  # user service claude-bg@<name> with its own tmux, so it survives the app closing, SSH dropping and agent restarts.
  mkdir -p "$HOME/.local/bin"
  install -m 755 "$PACK/claude-bg/cbg" "$PACK/claude-bg/claude-bg-run" "$HOME/.local/bin/" 2>/dev/null \
    && install -m 644 "$PACK/claude-bg/claude-bg@.service" "$UNITS/" && ok "claude: background sessions (cbg new | cbg last | cbg ls)" \
    || warn "claude: claude-bg/ missing next to the installer - background sessions not set up"
  local list="claude-remote.service"
  if [ -n "$HL_CLAUDE_MAIN_SESSION" ]; then
    cat > "$UNITS/claude-main.service" <<EOF
[Unit]
Description=Main Claude Code session, resumed at boot with Remote Control
After=network-online.target claude-remote.service

[Service]
Type=forking
WorkingDirectory=%h
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/tmux new-session -d -s claude-main '$C --resume $HL_CLAUDE_MAIN_SESSION --remote-control "$(hostname) main session"; echo "claude exited: \$?"; sleep 30'
# The home folder's "trust this folder?" question is asked on every start (trust is not saved for a home folder): answer it.
ExecStartPost=/bin/sh -c 'for i in \$(seq 1 30); do sleep 2; if /usr/bin/tmux capture-pane -p -t claude-main 2>/dev/null | grep -q "Trust %h"; then /usr/bin/tmux send-keys -t claude-main y Enter; exit 0; fi; done; exit 0'
ExecStop=/usr/bin/tmux kill-session -t claude-main
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
EOF
    list="$list claude-main.service"
  fi
  if [ -n "$HL_CLAUDE_WATCH_DIR" ] && [ -f "$HL_CLAUDE_WATCH_DIR/start.sh" ]; then
    cat > "$UNITS/claude-watch.service" <<EOF
[Unit]
Description=Claude Watch bridge (Claude Code on the watch): bridge + quick tunnel
After=network-online.target

[Service]
WorkingDirectory=$HL_CLAUDE_WATCH_DIR
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/bin/bash ./start.sh
Restart=always
RestartSec=20

[Install]
WantedBy=default.target
EOF
    list="$list claude-watch.service"
  elif [ -n "$HL_CLAUDE_WATCH_DIR" ]; then
    warn "claude: no start.sh in $HL_CLAUDE_WATCH_DIR - claude-watch service not made"
  fi
  # shellcheck disable=SC2086
  user_enable $list && ok "claude: $list (tmux sessions; attach with: tmux attach -t claude-remote)" \
    || warn "claude: services did not start - look at: systemctl --user status claude-remote"
}
setup_clamav() {
  sudo_apt install -y clamav clamav-daemon clamav-freshclam >/dev/null 2>&1 || { warn "clamav: could not install"; return 0; }
  sudo systemctl enable --now clamav-freshclam >/dev/null 2>&1 || true
  sudo systemctl enable --now clamav-daemon >/dev/null 2>&1 || true
  ok "clamav: virus scanner installed (signatures update by themselves; clamd needs about 1 GB of RAM)"
}
adguard_on_tailscale() {  # AdGuard (host network) also listens on this server's Tailscale address = DNS for the tailnet
  local TS conf="$SV/adguard/conf/AdGuardHome.yaml"
  TS="$(DK exec tailscale tailscale ip -4 2>/dev/null | head -1)"
  [ -n "$TS" ] && sudo test -s "$conf" || return 0
  # at boot AdGuard may start before tailscale0 exists: let it bind the address anyway (else it crash-loops)
  echo "net.ipv4.ip_nonlocal_bind = 1" | sudo tee /etc/sysctl.d/99-homelab-nonlocal-bind.conf >/dev/null && sudo sysctl -q --system
  if ! sudo grep -q -- "- $TS\$" "$conf"; then
    sudo sed -i "/^  bind_hosts:/a\    - $TS" "$conf" && (cd "$SV/adguard" && DK compose restart >/dev/null 2>&1)
  fi
  ok "adguard: also answers DNS on the Tailscale address $TS"
  todo "Tailscale admin console > DNS: add nameserver $TS and switch on Override local DNS (ad blocking away from home)"
}
setup_tailscale() {
  # Preferred: Tailscale in Docker (kernel tun device, host network) - no tailscale package on the host.
  if [ -f "$PACK/services/tailscale/docker-compose.yml" ] && DK compose version >/dev/null 2>&1; then
    mkdir -p "$SV/tailscale/state" "$SV/tailscale/run"; copy_compose tailscale
    compose_up tailscale || return 0
    if DK exec tailscale tailscale status >/dev/null 2>&1; then ok "tailscale: running and logged in"; adguard_on_tailscale
    else todo "Tailscale: run  docker exec tailscale tailscale up --hostname=$(hostname) --accept-dns=false  and open the link it prints, then run this part again"; fi
    return 0
  fi
  if ! command -v tailscale >/dev/null; then
    retry sh -c 'curl -fsSL https://tailscale.com/install.sh | sh' >/dev/null 2>&1 || true
  fi
  if command -v tailscale >/dev/null; then
    sudo systemctl enable --now tailscaled >/dev/null 2>&1 || true
    ok "tailscale: installed"
    tailscale status >/dev/null 2>&1 || todo "Tailscale: run  sudo tailscale up  and log in with your own account"
  else
    warn "tailscale: download failed - get the static build from https://pkgs.tailscale.com/stable/#static and run again"
  fi
}
setup_kicad() {
  if dpkg -s kicad 2>/dev/null | grep -q '^Version: 10'; then ok "kicad: KiCad 10 already installed"; return 0; fi
  sudo_apt install -y software-properties-common >/dev/null 2>&1 || true
  sudo add-apt-repository -y ppa:kicad/kicad-10.0-releases >/dev/null 2>&1 || { warn "kicad: could not add the KiCad 10 PPA"; return 0; }
  sudo_apt update -qq >/dev/null 2>&1 || true
  retry sudo_apt install -y kicad >/dev/null 2>&1 && ok "kicad: KiCad 10 installed" || warn "kicad: install failed (a big download - run again)"
}
setup_devtools() {
  local p=(openjdk-17-jdk openjdk-21-jdk nodejs npm pipx gcc-arm-none-eabi openscad qemu-system-x86 qemu-utils tmux git unzip)
  retry sudo_apt install -y "${p[@]}" >/dev/null 2>&1 && ok "devtools: ${p[*]}" || warn "devtools: some packages did not install"
  command -v pio >/dev/null || pipx install platformio >/dev/null 2>&1 && ok "devtools: PlatformIO (pipx)" || warn "devtools: PlatformIO not installed"
  # ESP32 builds on Python 3.14 failed to link without it ("No module named SCons.Tool.FortranCommon", FIXES-LOG 65)
  "$HOME/.local/bin/pio" pkg install -g -t platformio/tool-scons >/dev/null 2>&1 || true
  if ! command -v arduino-cli >/dev/null && [ ! -x "$HOME/.local/bin/arduino-cli" ]; then
    mkdir -p "$HOME/.local/bin"
    retry sh -c "curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh | BINDIR=$HOME/.local/bin sh" >/dev/null 2>&1 \
      && ok "devtools: arduino-cli in ~/.local/bin" || warn "devtools: arduino-cli download failed"
  fi
  grep -q 'ANDROID_HOME' "$HOME/.profile" 2>/dev/null || cat >> "$HOME/.profile" <<'EOF'

# Development tools (install-everything.sh devtools)
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64
export ANDROID_HOME="$HOME/Android/Sdk"
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export PATH="$HOME/.local/bin:$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/platform-tools:$PATH"
alias get_idf='. "$HOME/esp/esp-idf/export.sh"'
EOF
  [ -d "$HOME/Android/Sdk/cmdline-tools" ] || todo "Android SDK (to build the apps): see  bash install-everything.sh --manual"
  [ -d "$HOME/esp/esp-idf" ] || todo "ESP-IDF (ESP32 firmware), only if you need it: see  bash install-everything.sh --manual"
}

# ---------------------------------------------------------------------------------------------
# Docker services
# ---------------------------------------------------------------------------------------------
SV="$HOME/services"; CRED="$SV/credentials.txt"; INTEG="$SV/integrations.env"
newpw() { openssl rand -hex "${1:-12}"; }
DK() { if docker info >/dev/null 2>&1; then docker "$@"; else sudo docker "$@"; fi; }   # the docker group only counts after a new login
cred() {  # cred "Name" "rest of line" - adds a login line once
  touch "$CRED"; chmod 600 "$CRED"
  grep -q "^$1 " "$CRED" 2>/dev/null || printf '%s   %s\n' "$1" "$2" >> "$CRED"
}
cred_pw() { grep "^$1 " "$CRED" 2>/dev/null | head -1 | sed -n 's/.*password: *\([^ ]*\).*/\1/p' || true; }
cred_field() { grep "^$1 " "$CRED" 2>/dev/null | head -1 | sed -n "s/.*$2: *\([^ ]*\).*/\1/p" || true; }
integ() {  # integ NAME value - sets one line in integrations.env (for the Homelab program)
  [ -n "$2" ] || return 0
  touch "$INTEG"; chmod 600 "$INTEG"
  sed -i "/^$1=/d" "$INTEG"; printf '%s=%s\n' "$1" "$2" >> "$INTEG"
}
fill() {  # fill template destination - placeholders replaced, new secrets for every @GENERATED@
  local line
  ( umask 077
    while IFS= read -r line || [ -n "$line" ]; do
      line="${line%$'\r'}"
      while [[ "$line" == *@GENERATED@* ]]; do line="${line/@GENERATED@/$(newpw 24)}"; done
      line="${line//@UID@/$(id -u)}"; line="${line//@GID@/$(id -g)}"; line="${line//@LAN_IP@/${IP:-127.0.0.1}}"
      line="${line//@HOMELAB_CLOUD@/$CLOUD}"; line="${line//@PAPERLESS_INBOX@/$INBOX}"; line="${line//@HOME@/$HOME}"
      line="${line//@RENDER_GID@/$(getent group render | cut -d: -f3)}"; line="${line//@DOCKER_GID@/$(getent group docker | cut -d: -f3)}"
      line="${line//@TZ@/$HL_TZ}"; line="${line//@OCR_LANGS@/$HL_OCR_LANGS}"; line="${line//@OCR_EXTRA@/$OCR_EXTRA}"
      line="${line//@VOICE_LANG@/$HL_VOICE_LANG}"; line="${line//@PIPER_VOICE@/$HL_PIPER_VOICE}"; line="${line//@WAKE_WORD@/$HL_WAKE_WORD}"
      printf '%s\n' "$line"
    done < "$1" > "$2" )
}
env_val() { sed -n "s/^$2=//p" "$1" 2>/dev/null | head -1 | tr -d '\r' || true; }
copy_compose() {  # copy_compose name - the pack's compose file (+ .env) into ~/services/<name>; existing ones are kept
  mkdir -p "$SV/$1"
  if [ -f "$SV/$1/docker-compose.yml" ]; then ok "$1: kept the existing docker-compose.yml"
  else fill "$PACK/services/$1/docker-compose.yml" "$SV/$1/docker-compose.yml"; chmod 644 "$SV/$1/docker-compose.yml"; fi
  if [ -f "$PACK/services/$1/env.template" ]; then
    if [ -f "$SV/$1/.env" ]; then ok "$1: kept the existing .env"; else fill "$PACK/services/$1/env.template" "$SV/$1/.env"; fi
  fi
}
compose_up() {  # compose_up name - download (with retries) and start
  (cd "$SV/$1" && retry DK compose pull -q && DK compose up -d) >/dev/null 2>&1 \
    && ok "$1 started" || { warn "$1 did not start - try:  cd $SV/$1 && docker compose up -d"; return 1; }
}

setup_adguard() {
  copy_compose adguard; mkdir -p "$SV/adguard/work" "$SV/adguard/conf"
  compose_up adguard || return 0
  local U="http://127.0.0.1:3003" PW
  if ! sudo test -s "$SV/adguard/conf/AdGuardHome.yaml"; then
    # First start: AdGuard waits on port 3000 for its set-up page; answer it here instead.
    wait_url http://127.0.0.1:3000/control/install/get_addresses 30 || { warn "adguard: set-up page did not answer - open http://${IP:-this-machine}:3000 yourself"; return 0; }
    PW="$(newpw)"
    if curl -s -f -o /dev/null -H 'Content-Type: application/json' -X POST http://127.0.0.1:3000/control/install/configure \
         -d "{\"web\":{\"ip\":\"0.0.0.0\",\"port\":3003},\"dns\":{\"ip\":\"${IP:-0.0.0.0}\",\"port\":53},\"username\":\"admin\",\"password\":\"$PW\"}"; then
      sed -i '/^AdGuard Home /d' "$CRED" 2>/dev/null || true
      cred "AdGuard Home" "http://${IP:-this-machine}:3003   user: admin   password: $PW"
      ok "adguard: web page on port 3003, DNS on ${IP:-this machine}:53"
    else
      warn "adguard: automatic set-up failed (is something else using port 53? systemd-resolved's stub listener is fine on 127.0.0.53) - open http://${IP:-this-machine}:3000"; return 0
    fi
  fi
  PW="$(cred_pw "AdGuard Home")"
  integ ADGUARD_URL "http://${IP:-127.0.0.1}:3003"; integ ADGUARD_USER admin; integ ADGUARD_PASSWORD "$PW"
  if [ -n "$PW" ] && wait_url "$U" 15; then
    curl -s -u "admin:$PW" "$U/control/filtering/status" | jq -c '.filters[]? | select(.enabled==false) | {url, name}' 2>/dev/null |
    while IFS= read -r f; do
      curl -s -o /dev/null -u "admin:$PW" -H 'Content-Type: application/json' -X POST "$U/control/filtering/set_url" \
        -d "$(jq -nc --argjson f "$f" '{url:$f.url, whitelist:false, data:{name:$f.name, url:$f.url, enabled:true}}')"
    done
    curl -s -o /dev/null -u "admin:$PW" -H 'Content-Type: application/json' -X POST "$U/control/filtering/refresh" -d '{"whitelist":false}' \
      && ok "adguard: filter lists on and up to date"
  fi
  # The phone ad blocker (VPN) forwards what it does not block to AdGuard.
  [ -n "$IP" ] && (cd "$DEST/agent" && add_section dns "upstream = \"$IP\"")
  todo "Router: set the DNS server (DHCP settings) to ${IP:-this server} so every device uses AdGuard"
}

immich_tune() {  # immich_tune KEY - watch folders, faces + smart search on; heavy jobs one at a time on small machines
  local K="$1" U="http://127.0.0.1:2283/api" F
  F='.library.watch.enabled=true | .machineLearning.enabled=true | .machineLearning.clip.enabled=true | .machineLearning.facialRecognition.enabled=true'
  if [ "$HL_IMMICH_LOW_CONCURRENCY" = 1 ]; then
    F="$F | .job.thumbnailGeneration.concurrency=1 | .job.metadataExtraction.concurrency=2 | .job.videoConversion.concurrency=1 | .job.faceDetection.concurrency=1 | .job.smartSearch.concurrency=1 | (if .job.ocr then .job.ocr.concurrency=1 else . end)"
  fi
  curl -s -f -H "x-api-key: $K" "$U/system-config" | jq -c "$F" \
    | curl -s -f -o /dev/null -H "x-api-key: $K" -H 'Content-Type: application/json' -X PUT "$U/system-config" -d @- \
    && ok "immich: settings applied (watch on, faces + smart search on$([ "$HL_IMMICH_LOW_CONCURRENCY" = 1 ] && echo ', heavy jobs one at a time'))" \
    || warn "immich: could not apply the settings"
}
setup_immich() {
  mkdir -p "$CLOUD"; copy_compose immich
  compose_up immich || return 0
  local U="http://127.0.0.1:2283/api" PW TOK KEY ME LIB
  wait_url "$U/server/ping" 150 || { warn "immich: not answering yet - look at: docker logs immich_server"; return 0; }
  if [ "$(curl -s "$U/server/config" | jq -r .isInitialized)" = false ]; then
    PW="$(newpw)"
    curl -s -f -o /dev/null -H 'Content-Type: application/json' -X POST "$U/auth/admin-sign-up" \
      -d "{\"email\":\"admin@homelab.local\",\"name\":\"Admin\",\"password\":\"$PW\"}" || { warn "immich: could not create the admin user"; return 0; }
    sed -i '/^Immich /d' "$CRED" 2>/dev/null || true
    cred "Immich" "http://${IP:-this-machine}:2283   user: admin@homelab.local   password: $PW"
    TOK="$(curl -s -H 'Content-Type: application/json' -X POST "$U/auth/login" -d "{\"email\":\"admin@homelab.local\",\"password\":\"$PW\"}" | jq -r .accessToken)"
    KEY="$(curl -s -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' -X POST "$U/api-keys" -d '{"name":"homelab","permissions":["all"]}' | jq -r .secret)"
    if [ -n "$KEY" ] && [ "$KEY" != null ]; then
      cred "Immich-API-key" "name: homelab (full access)   key: $KEY"
      ME="$(curl -s -H "x-api-key: $KEY" "$U/users/me" | jq -r .id)"
      LIB="$(curl -s -H "x-api-key: $KEY" -H 'Content-Type: application/json' -X POST "$U/libraries" \
        -d "{\"ownerId\":\"$ME\",\"name\":\"Homelab cloud\",\"importPaths\":[\"/mnt/homelab-cloud\"],\"exclusionPatterns\":[\"**/@eaDir/**\",\"**/._*\",\"**/#recycle/**\",\"**/.*/**\",\"**/Paperless/**\"]}" | jq -r .id)"
      [ -n "$LIB" ] && [ "$LIB" != null ] && curl -s -o /dev/null -H "x-api-key: $KEY" -X POST "$U/libraries/$LIB/scan" \
        && ok "immich: admin, API key and the Homelab cloud photo library ready"
    else
      warn "immich: admin made, but no API key - make one in the web page (Account settings > API keys)"
    fi
    curl -s -o /dev/null -H "Authorization: Bearer $TOK" -X POST "$U/auth/logout" || true
  else
    ok "immich: already set up (kept)"
  fi
  KEY="$(cred_field Immich-API-key key)"
  if [ -n "$KEY" ]; then integ IMMICH_URL http://127.0.0.1:2283; integ IMMICH_API_KEY "$KEY"; immich_tune "$KEY"; fi
}

setup_paperless() {
  mkdir -p "$INBOX"; copy_compose paperless
  compose_up paperless || return 0
  local U="http://127.0.0.1:8000" PW TOK
  PW="$(env_val "$SV/paperless/.env" PAPERLESS_ADMIN_PASSWORD)"
  cred "Paperless-ngx" "http://${IP:-this-machine}:8000   user: admin   password: $PW"
  # The first start prepares its database for a few minutes.
  for _ in $(seq 1 60); do
    TOK="$(curl -s -m 5 -X POST -d username=admin --data-urlencode "password=$PW" "$U/api/token/" 2>/dev/null | jq -r .token 2>/dev/null)" || true
    [ -n "$TOK" ] && [ "$TOK" != null ] && break; TOK=""; sleep 5
  done
  if [ -n "$TOK" ]; then integ PAPERLESS_URL "$U"; integ PAPERLESS_TOKEN "$TOK"; ok "paperless: ready, inbox = $INBOX"
  else warn "paperless: not answering yet - it may still be starting; run this script again later"; fi
}

setup_qbittorrent() {
  mkdir -p "$HOME/Downloads/torrents" "$HOME/Movies" "$HOME/Music" "$HOME/Books" "$SV/qbittorrent/config"
  copy_compose qbittorrent
  compose_up qbittorrent || return 0
  local U="http://127.0.0.1:8085" PW TMP J c
  PW="$(cred_pw qBittorrent)"
  if [ -z "$PW" ]; then
    # First start: it prints a one-time password in its log. Replace it with a permanent one.
    for _ in $(seq 1 30); do TMP="$(DK logs qbittorrent 2>&1 | sed -n 's/.*temporary password is provided for this session: *//p' | tail -1 | tr -d '\r ')"; [ -n "$TMP" ] && break; sleep 2; done
    [ -n "$TMP" ] || { warn "qbittorrent: no temporary password in its log - set one in the web page"; return 0; }
    PW="$(newpw)"; J="$(mktemp)"
    curl -s -c "$J" -H "Referer: $U" --data-urlencode username=admin --data-urlencode "password=$TMP" "$U/api/v2/auth/login" >/dev/null
    # Seeding is on, but stops (pauses) at share ratio 2.0. Change it in the web page: Options > BitTorrent.
    curl -s -f -o /dev/null -b "$J" -H "Referer: $U" --data-urlencode \
      "json={\"web_ui_password\":\"$PW\",\"max_ratio_enabled\":true,\"max_ratio\":2.0,\"max_ratio_act\":0}" "$U/api/v2/app/setPreferences" \
      || { warn "qbittorrent: could not set the password"; rm -f "$J"; return 0; }
    for c in movies:/movies music:/music books:/books anime:/anime other:/downloads; do
      curl -s -o /dev/null -b "$J" -H "Referer: $U" --data-urlencode "category=${c%%:*}" --data-urlencode "savePath=${c#*:}" "$U/api/v2/torrents/createCategory"
    done
    rm -f "$J"
    cred "qBittorrent" "http://${IP:-this-machine}:8085   user: admin   password: $PW"
    ok "qbittorrent: password set, categories movies/music/books/anime/other, seeding stops at ratio 2.0"
  fi
  integ QBIT_URL "$U"; integ QBIT_USER admin; integ QBIT_PASSWORD "$PW"
}

setup_jellyfin() {
  mkdir -p "$HOME/Movies" "$HOME/TV" "$HOME/Music" "$HOME/Books" "$HOME/Downloads/torrents" "$SV/jellyfin/config" "$SV/jellyfin/cache"
  copy_compose jellyfin
  if [ ! -e /dev/dri/renderD128 ]; then
    # No Intel/AMD graphics: drop the hardware-transcoding lines, or the container does not start.
    sed -i '/^ *group_add:/d; /RENDER_GID/d; /^ *devices:/d; /- \/dev\/dri:\/dev\/dri/d' "$SV/jellyfin/docker-compose.yml"
    warn "jellyfin: no /dev/dri on this machine - hardware transcoding off"
  fi
  compose_up jellyfin || return 0
  local U="http://127.0.0.1:8096" PW TOK KEY A J='Content-Type: application/json'
  local DEV='MediaBrowser Client="homelab-setup", Device="installer", DeviceId="homelab-installer", Version="1.0"'
  wait_url "$U/System/Info/Public" 90 || { warn "jellyfin: not answering yet - look at: docker logs jellyfin"; return 0; }
  for _ in $(seq 1 30); do curl -s -f -o /dev/null "$U/System/Info/Public" && break; sleep 2; done
  if [ "$(curl -s "$U/System/Info/Public" | jq -r .StartupWizardCompleted)" = false ]; then
    PW="$(newpw)"
    curl -s -f -o /dev/null -X POST "$U/Startup/Configuration" -H "$J" \
      -d "{\"ServerName\":\"$(hostname)\",\"UICulture\":\"en-US\",\"MetadataCountryCode\":\"$HL_COUNTRY\",\"PreferredMetadataLanguage\":\"en\"}" \
      && curl -s -f -o /dev/null "$U/Startup/User" \
      && curl -s -f -o /dev/null -X POST "$U/Startup/User" -H "$J" -d "{\"Name\":\"$HL_ADMIN_USER\",\"Password\":\"$PW\"}" \
      && curl -s -f -o /dev/null -X POST "$U/Startup/RemoteAccess" -H "$J" -d '{"EnableRemoteAccess":true,"EnableAutomaticPortMapping":false}' \
      && curl -s -f -o /dev/null -X POST "$U/Startup/Complete" || { warn "jellyfin: automatic set-up failed - open http://${IP:-this-machine}:8096"; return 0; }
    sed -i '/^Jellyfin /d' "$CRED" 2>/dev/null || true
    cred "Jellyfin" "http://${IP:-this-machine}:8096   user: $HL_ADMIN_USER   password: $PW"
    TOK="$(curl -s -X POST "$U/Users/AuthenticateByName" -H "$J" -H "Authorization: $DEV" -d "{\"Username\":\"$HL_ADMIN_USER\",\"Pw\":\"$PW\"}" | jq -r .AccessToken)"
    # Jellyfin 12 only accepts the token in the Authorization header (not X-Emby-Token / ?api_key=).
    A="Authorization: $DEV, Token=\"$TOK\""
    curl -s -o /dev/null -X POST "$U/Auth/Keys?app=homelab" -H "$A"
    KEY="$(curl -s "$U/Auth/Keys" -H "$A" | jq -r '.Items[]? | select(.AppName=="homelab") | .AccessToken' | head -1)"
    if [ -n "$KEY" ] && [ "$KEY" != null ]; then
      cred "Jellyfin-API-key" "name: homelab   key: $KEY"
      A="Authorization: MediaBrowser Token=\"$KEY\""
      for l in Movies:movies:/media/movies Shows:tvshows:/media/tv Music:music:/media/music Audiobooks:books:/media/books; do
        IFS=: read -r n t p <<< "$l"
        curl -s -o /dev/null -X POST "$U/Library/VirtualFolders?name=$n&collectionType=$t&refreshLibrary=false" -H "$A" -H "$J" \
          -d "{\"LibraryOptions\":{\"EnableRealtimeMonitor\":true,\"MetadataCountryCode\":\"$HL_COUNTRY\",\"PreferredMetadataLanguage\":\"en\",\"PathInfos\":[{\"Path\":\"$p\"}]}}"
      done
      if [ -e /dev/dri/renderD128 ] && grep -qi intel /proc/cpuinfo; then   # Intel Quick Sync (QSV)
        curl -s "$U/System/Configuration/encoding" -H "$A" \
          | jq -c '.HardwareAccelerationType="qsv" | .VaapiDevice="/dev/dri/renderD128" | .EnableHardwareEncoding=true | .HardwareDecodingCodecs=["h264","hevc","mpeg2video","vc1","vp8","vp9"] | .EnableDecodingColorDepth10Hevc=true | .EnableDecodingColorDepth10Vp9=true' \
          | curl -s -o /dev/null -X POST "$U/System/Configuration/encoding" -H "$A" -H "$J" -d @-
      fi
      curl -s -o /dev/null -X POST "$U/Library/Refresh" -H "$A"
      ok "jellyfin: user $HL_ADMIN_USER, libraries Movies/Music/Audiobooks (watched), first scan started"
    else
      warn "jellyfin: set up, but no API key - make one in Dashboard > API Keys (name: homelab)"
    fi
  else
    ok "jellyfin: already set up (kept)"
  fi
  integ JELLYFIN_URL "http://${IP:-127.0.0.1}:8096"; integ JELLYFIN_API_KEY "$(cred_field Jellyfin-API-key key)"
  todo "Jellyfin on the TV/phone: install the Jellyfin app, server http://${IP:-this-server}:8096, login in $CRED"
}

setup_homeassistant() {
  local s PW T
  mkdir -p "$SV/homeassistant/config" "$SV/esphome/config" "$SV/wyoming"
  for s in wyoming esphome homeassistant; do copy_compose "$s"; done
  cp "$PACK/services/homeassistant/ha-setup.py" "$SV/homeassistant/ha-setup.py" 2>/dev/null || true
  compose_up wyoming || true      # speech-to-text (whisper), text-to-speech (piper), wake word - ~1.5 GB
  compose_up esphome || true      # ESPHome dashboard on port 6052
  compose_up homeassistant || return 0
  wait_url http://127.0.0.1:8123/api/onboarding 150 || { warn "homeassistant: not answering yet - open http://${IP:-this-machine}:8123 later"; return 0; }
  PW="$(cred_pw "Home Assistant")"
  if [ -z "$PW" ]; then PW="$(newpw)"; cred "Home Assistant" "http://${IP:-this-machine}:8123   user: $HL_ADMIN_USER   password: $PW"; fi
  T="$(mktemp)"; chmod 600 "$T"
  if HA_PASSWORD="$PW" HA_USER="$HL_ADMIN_USER" HA_NAME="$HL_ADMIN_NAME" HA_COUNTRY="$HL_COUNTRY" HA_TZ="$HL_TZ" \
     HA_CURRENCY="$HL_CURRENCY" HA_LAT="$HL_LAT" HA_LON="$HL_LON" HA_VOICE_LANG="$HL_VOICE_LANG" \
     HA_TTS_LANG="${HL_PIPER_VOICE%%-*}" HA_WAKE_WORD="$HL_WAKE_WORD" "$PY" "$SV/homeassistant/ha-setup.py" http://127.0.0.1:8123 "$T"; then
    grep -q '^HASS_TOKEN=' "$T" && cred "Home-Assistant-token" "name: homelab (long-lived)   token: $(env_val "$T" HASS_TOKEN)"
    ok "homeassistant: owner $HL_ADMIN_USER, $HL_COUNTRY / $HL_TZ, local voice ($HL_VOICE_LANG)"
  else
    warn "homeassistant: automatic set-up did not finish - open http://${IP:-this-machine}:8123 (the password is in $CRED)"
  fi
  rm -f "$T"
  integ HASS_TOKEN "$(cred_field Home-Assistant-token token)"
  integ HASS_URL "http://${IP:-127.0.0.1}:8123"
  todo "Google Home <-> Home Assistant, Ring, ESP32 voice satellite: see docs/OWNER-TODO-GUIDE.md"
}

setup_forgejo() {
  mkdir -p "$SV/forgejo/data" "$SV/forgejo/runner"
  copy_compose forgejo
  (cd "$SV/forgejo" && retry DK compose pull -q && DK compose up -d forgejo) >/dev/null 2>&1 \
    && ok "forgejo started" || { warn "forgejo did not start - try:  cd $SV/forgejo && docker compose up -d"; return 0; }
  local U="http://127.0.0.1:3005" PW TOK RT
  wait_url "$U/api/healthz" 90 || { warn "forgejo: not answering yet - look at: docker logs forgejo"; return 0; }
  PW="$(cred_pw Forgejo)"
  if [ -z "$PW" ]; then
    PW="$(newpw)"
    DK exec -u git forgejo forgejo admin user create --admin --username "$GIT_USER" --email "$HL_ADMIN_EMAIL" \
      --password "$PW" --must-change-password=false >/dev/null 2>&1 || { warn "forgejo: could not create the admin user"; return 0; }
    cred "Forgejo" "http://${IP:-this-machine}:3005 (git over ssh: port 2222)   user: $GIT_USER   password: $PW"
    TOK="$(curl -s -u "$GIT_USER:$PW" -H 'Content-Type: application/json' -X POST "$U/api/v1/users/$GIT_USER/tokens" \
      -d '{"name":"homelab","scopes":["write:repository","write:user","write:organization","write:issue","read:misc"]}' | jq -r .sha1)"
    if [ -n "$TOK" ] && [ "$TOK" != null ]; then cred "Forgejo-token" "name: homelab (repo/user/org/issue)   token: $TOK"
    else warn "forgejo: no access token - make one in the web page (Settings > Applications)"; fi
    ok "forgejo: admin $GIT_USER made"
  else
    ok "forgejo: already set up (kept)"
  fi
  integ FORGEJO_URL "http://${IP:-127.0.0.1}:3005"; integ FORGEJO_TOKEN "$(cred_field Forgejo-token token)"
  # The runner (Forgejo Actions / CI): register once, then start it. Jobs run in Docker on this machine.
  if [ ! -s "$SV/forgejo/runner/.runner" ]; then
    RT="$(DK exec -u git forgejo forgejo actions generate-runner-token 2>/dev/null | tail -1 | tr -d '\r')"
    if [ -n "$RT" ] && DK run --rm -d --name forgejo-runner-register -u "$(id -u):$(id -g)" -v "$SV/forgejo/runner:/data" -w /data \
         code.forgejo.org/forgejo/runner:13 sh -c "forgejo-runner generate-config > /data/config.yml && forgejo-runner register --no-interactive --instance http://${IP:-127.0.0.1}:3005 --token $RT --name $(hostname)-runner --labels ubuntu-latest:docker://node:20-bookworm" >/dev/null 2>&1; then
      for _ in $(seq 1 30); do [ -s "$SV/forgejo/runner/.runner" ] && break; sleep 2; done
    fi
    chmod 600 "$SV/forgejo/runner/.runner" 2>/dev/null || true
  fi
  if [ -s "$SV/forgejo/runner/.runner" ]; then
    (cd "$SV/forgejo" && DK compose up -d runner) >/dev/null 2>&1 && ok "forgejo: CI runner registered and running (label ubuntu-latest)" \
      || warn "forgejo: runner did not start - look at: docker logs forgejo-runner"
  else
    warn "forgejo: could not register the CI runner - see $SV/forgejo/runner"
  fi
}

setup_mqtt() {
  mkdir -p "$SV/mosquitto"
  [ -f "$SV/mosquitto/docker-compose.yml" ] || cp -r "$PACK/services/mosquitto/." "$SV/mosquitto/"
  (cd "$SV/mosquitto" && bash make-users.sh) >/dev/null 2>&1 || { warn "mqtt: could not make the Mosquitto users"; return 0; }
  compose_up mosquitto || return 0
  ok "mqtt: Mosquitto on port 1883 (users homelab, hass, ringmqtt; passwords in $CRED)"
  if grep -q '^HASS_TOKEN=.' "$INTEG" 2>/dev/null; then
    "$PY" "$SV/mosquitto/ha-mqtt-setup.py" >/dev/null 2>&1 && ok "mqtt: Home Assistant's MQTT integration added" \
      || warn "mqtt: could not add the MQTT integration to Home Assistant (add it in HA: Settings > Devices > MQTT)"
  fi
}
setup_ring() {
  [ -s "$SV/mosquitto/.passwords" ] || { warn "ring: needs the mqtt part first"; return 0; }
  mkdir -p "$SV/ring-mqtt"
  [ -f "$SV/ring-mqtt/docker-compose.yml" ] || cp "$PACK/services/ring-mqtt/docker-compose.yml" "$PACK/services/ring-mqtt/make-config.py" "$SV/ring-mqtt/"
  [ -f "$SV/ring-mqtt/.env" ] || printf 'TZ=%s\n' "$HL_TZ" > "$SV/ring-mqtt/.env"
  "$PY" "$SV/ring-mqtt/make-config.py" >/dev/null || { warn "ring: could not write its config"; return 0; }
  compose_up ring-mqtt || return 0
  ok "ring: ring-mqtt running (RTSP 8554)"
  [ -s "$SV/ring-mqtt/data/ring-state.json" ] || todo "Ring: open http://${IP:-this-server}:55123 once, log in with your Ring e-mail, password and the 2-step code"
}
setup_arr() {
  grep -q '^QBIT_PASSWORD=.' "$INTEG" 2>/dev/null || { warn "arr: needs the qbittorrent part first"; return 0; }
  mkdir -p "$SV/arr" "$HOME/TV"
  copy_compose arr
  cp "$PACK/services/arr/arr-setup.py" "$SV/arr/" 2>/dev/null || true
  sed -i "s#\${HOME}#$HOME#g" "$SV/arr/docker-compose.yml"      # docker may run through sudo, which has another home folder
  (cd "$SV/arr" && retry DK compose --profile extra pull -q && DK compose --profile extra up -d) >/dev/null 2>&1 \
    || { warn "arr: did not start - try:  cd $SV/arr && docker compose up -d"; return 0; }
  local i; for i in $(seq 1 60); do [ -s "$SV/arr/radarr/config.xml" ] && [ -s "$SV/arr/prowlarr/config.xml" ] && break; sleep 3; done
  sleep 10
  (cd "$SV/arr" && ARR_USER="$HL_ADMIN_USER" "$PY" arr-setup.py) >/dev/null 2>&1 && ok "arr: Prowlarr + Radarr linked to qBittorrent, logins in $CRED" \
    || warn "arr: automatic set-up did not finish - run:  cd $SV/arr && $PY arr-setup.py"
  # LazyLibrarian (books + audiobooks), each app's own qBittorrent category, Prowlarr -> LazyLibrarian (2026-11-16)
  cp "$PACK/services/arr/arr-extras.py" "$SV/arr/" 2>/dev/null || true
  mkdir -p "$HOME/Books/Audiobooks"
  (cd "$SV/arr" && ARR_USER="$HL_ADMIN_USER" "$PY" arr-extras.py) >/dev/null 2>&1 && ok "arr: LazyLibrarian on :5299, per-app download categories" \
    || warn "arr: extras did not finish - run:  cd $SV/arr && $PY arr-extras.py"
}


# ---------------------------------------------------------------- 2026-11-15 parts
setup_firefox() {  # Mozilla's .deb (Ubuntu's Firefox/Chromium are snaps that fail on the virtual screen)
  sudo install -d -m 0755 /etc/apt/keyrings
  curl -fsSL https://packages.mozilla.org/apt/repo-signing-key.gpg | sudo tee /etc/apt/keyrings/packages.mozilla.org.asc >/dev/null
  echo "deb [signed-by=/etc/apt/keyrings/packages.mozilla.org.asc] https://packages.mozilla.org/apt mozilla main" | sudo tee /etc/apt/sources.list.d/mozilla.list >/dev/null
  printf 'Package: *\nPin: origin packages.mozilla.org\nPin-Priority: 1000\n' | sudo tee /etc/apt/preferences.d/mozilla >/dev/null
  retry sudo_apt update >/dev/null 2>&1; retry sudo_apt install -y firefox >/dev/null 2>&1 && ok "Firefox installed" || warn "firefox: install failed"
}
setup_convert() {
  retry sudo_apt install -y --no-install-recommends ffmpeg libreoffice-core-nogui libreoffice-writer-nogui libreoffice-calc-nogui \
    libreoffice-impress-nogui ghostscript qpdf pandoc imagemagick poppler-utils >/dev/null 2>&1 && ok "converter tools installed" || warn "convert: some tools failed to install"
}
setup_thumbs() {
  mkdir -p "$HOME/.config/systemd/user"
  sed "s#%h/homelab#$DEST#g" "$PACK/tools/homelab-thumbs.service" > "$HOME/.config/systemd/user/homelab-thumbs.service" 2>/dev/null \
    || cat > "$HOME/.config/systemd/user/homelab-thumbs.service" <<EOF
[Unit]
Description=Homelab: pre-make photo/video thumbnails
[Service]
ExecStart=$PY $DEST/agent/warm_thumbs.py
Nice=19
IOSchedulingClass=idle
MemoryMax=1500M
Restart=on-failure
RestartSec=60
[Install]
WantedBy=default.target
EOF
  user_enable homelab-thumbs.service && ok "thumbnail pre-maker running" || warn "thumbs: could not start"
}
setup_lora() {
  echo 'SUBSYSTEM=="tty", ATTRS{idVendor}=="303a", MODE="0660", GROUP="dialout", TAG+="uaccess", SYMLINK+="homelab-lora"' | sudo tee /etc/udev/rules.d/70-homelab-lora.rules >/dev/null
  sudo usermod -aG dialout "$USER"; sudo udevadm control --reload-rules; sudo udevadm trigger --subsystem-match=tty
  cat > "$HOME/.config/systemd/user/homelab-mesh-serial.service" <<EOF
[Unit]
Description=Homelab: Meshtastic radio on USB -> mesh hub
[Service]
ExecStart=$PY $DEST/agent/mesh_serial_bridge.py
Restart=always
RestartSec=20
MemoryMax=300M
[Install]
WantedBy=default.target
EOF
  user_enable homelab-mesh-serial.service && ok "LoRa radio bridge running (plug the radio into USB)" || warn "lora: could not start"
}
setup_powercap() {
  sudo install -m 755 "$PACK/tools/homelab-powercap" /usr/local/sbin/homelab-powercap && sudo install -m 644 "$PACK/tools/homelab-powercap.service" /etc/systemd/system/ \
    && sudo systemctl daemon-reload && sudo systemctl enable --now homelab-powercap.service >/dev/null 2>&1 && ok "CPU capped (~25 W server)" || warn "powercap: failed"
}
setup_safebox() {  # ~/SafeBox: if a second disk/LV is mounted there, files live on two drives; the copy goes to ~/.SafeBox-copy
  mkdir -p "$HOME/SafeBox" "$HOME/.SafeBox-copy" "$DEST/tools"
  sudo_apt install -y inotify-tools >/dev/null 2>&1 || true
  install -m 755 "$PACK/tools/safebox-mirror.sh" "$DEST/tools/safebox-mirror.sh"
  sed "s#%h/homelab/tools#$DEST/tools#" "$PACK/tools/homelab-safebox.service" > "$HOME/.config/systemd/user/homelab-safebox.service"
  user_enable homelab-safebox.service && ok "SafeBox mirror running (~/SafeBox -> ~/.SafeBox-copy)" || warn "safebox: could not start"
  mountpoint -q "$HOME/SafeBox" || todo "SafeBox: for real two-drive safety, mount a volume on the OTHER drive at ~/SafeBox (see docs)"
}
setup_vault() {
  sudo_apt install -y aria2 rsync git >/dev/null 2>&1 || true
  mkdir -p "$HOME/Vault" "$DEST/tools"; install -m 755 "$PACK/tools/vault-fetch.py" "$DEST/tools/vault-fetch.py"
  for u in homelab-vault.service homelab-vault.timer; do sed "s#%h/homelab/tools#$DEST/tools#" "$PACK/tools/$u" > "$HOME/.config/systemd/user/$u"; done
  systemctl --user daemon-reload; systemctl --user enable --now homelab-vault.timer >/dev/null 2>&1 && ok "Vault downloader scheduled (weekly; first run 30 min after boot)" \
    || warn "vault: could not schedule"
  todo "Vault: hundreds of GB; see the list with: python3 $DEST/tools/vault-fetch.py --list"
}
setup_kiwix() {
  mkdir -p "$HOME/Vault/kiwix" "$SV/kiwix"
  sed "s#\${HOME_DIR:-/home/USER}#$HOME#g" "$PACK/services/kiwix/docker-compose.yml" > "$SV/kiwix/docker-compose.yml"
  compose_up kiwix && ok "Kiwix on :8288 (put .zim files in ~/Vault/kiwix)" || warn "kiwix: could not start"
}

# ---------------------------------------------------------------- 2026-11-16 parts
setup_vpn() {  # the download apps behind a free Cloudflare WARP WireGuard tunnel (Gluetun); kill switch included
  [ -d "$SV/arr" ] && [ -d "$SV/qbittorrent" ] || { warn "vpn: needs the qbittorrent and arr parts first"; return 0; }
  mkdir -p "$SV/vpn"
  for f in docker-compose.yml make-warp-key.sh switch-on.sh start-vpn-apps.sh test-gluetun.sh; do
    cp -n "$PACK/services/vpn/$f" "$SV/vpn/" 2>/dev/null || true
  done
  chmod +x "$SV/vpn/"*.sh
  [ -s "$SV/vpn/.env" ] || (cd "$SV/vpn" && bash make-warp-key.sh) >/dev/null 2>&1 || { warn "vpn: could not make the WARP key - run:  bash $SV/vpn/make-warp-key.sh"; return 0; }
  # test the tunnel alone first (no ports, nothing else touched)
  (cd "$SV/vpn" && bash test-gluetun.sh) 2>&1 | grep -q 'tunnel IP: [0-9]' \
    || { warn "vpn: the tunnel test failed - see  bash $SV/vpn/test-gluetun.sh  (apps left WITHOUT the VPN)"; return 0; }
  (cd "$SV/qbittorrent" && DK compose stop) >/dev/null 2>&1 || true
  (cd "$SV/arr" && DK compose --profile extra stop) >/dev/null 2>&1 || true
  bash "$SV/vpn/switch-on.sh" >/dev/null 2>&1 && ok "vpn: qBittorrent + Prowlarr/Radarr/Sonarr/Lidarr/LazyLibrarian behind Cloudflare WARP" \
    || warn "vpn: switch-on did not finish - run:  bash $SV/vpn/switch-on.sh  (undo: the *.before-vpn compose files)"
  # at boot the apps must start after Gluetun (they share its network)
  sed "s#\$HOME#$HOME#g" "$SV/vpn/start-vpn-apps.sh" > "$SV/vpn/start-vpn-apps.sh.tmp" && mv "$SV/vpn/start-vpn-apps.sh.tmp" "$SV/vpn/start-vpn-apps.sh" && chmod +x "$SV/vpn/start-vpn-apps.sh"
  sudo tee /etc/systemd/system/homelab-vpn-apps.service >/dev/null <<EOF
[Unit]
Description=Homelab: start the download apps inside the VPN (Gluetun) after boot
After=docker.service network-online.target
Wants=network-online.target
Requires=docker.service
[Service]
Type=oneshot
ExecStart=$SV/vpn/start-vpn-apps.sh
TimeoutStartSec=900
[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload && sudo systemctl enable homelab-vpn-apps.service >/dev/null 2>&1 && ok "vpn: boot helper enabled" || warn "vpn: boot helper not enabled"
}
setup_steam() {  # Steam on the virtual screen (game save sync, e.g. Stardew Valley); needs 32-bit libraries
  sudo dpkg --add-architecture i386
  echo "steam steam/question select I AGREE" | sudo debconf-set-selections
  echo "steam steam/license note ''" | sudo debconf-set-selections
  retry sudo_apt update >/dev/null 2>&1 || true
  if retry sudo_apt install -y steam-installer >/dev/null 2>&1; then
    ok "steam: installed (/usr/games/steam)"
    todo "Steam: sign in once on the server's screen (app: Server > Machines > Screens), then start the game once so its saves exist"
  else warn "steam: install failed (multiverse on? apt busy?) - run this part again"; fi
}
setup_samba() {  # network drives: \\SERVER\Homelab (your cloud), \Public, \SafeBox - home network + Tailscale only
  retry sudo_apt install -y samba >/dev/null 2>&1 || { warn "samba: install failed"; return 0; }
  local acct cloud net
  acct="$(basename "$(ls -d "$DEST"/agent/cloud/*/ 2>/dev/null | head -1)" 2>/dev/null || echo "$USER")"
  cloud="$DEST/agent/cloud/$acct"; mkdir -p "$cloud" "$HOME/Public" "$HOME/SafeBox"
  net="${SUBNET:-192.168.1.}"; net="${net%%0/24}"
  sudo tee /etc/samba/homelab-shares.conf >/dev/null <<EOF
# Homelab network drives (install-everything.sh samba). Login: $USER + the Samba password in $CRED.
[Homelab]
   path = $cloud
   valid users = $USER
   read only = no
   hosts allow = 127. $net 100.64.0.0/10
[Public]
   path = $HOME/Public
   valid users = $USER
   read only = no
   hosts allow = 127. $net 100.64.0.0/10
[SafeBox]
   path = $HOME/SafeBox
   valid users = $USER
   read only = no
   hosts allow = 127. $net 100.64.0.0/10
EOF
  grep -q 'homelab-shares.conf' /etc/samba/smb.conf || sudo sed -i '/^\[global\]/a\   include = /etc/samba/homelab-shares.conf' /etc/samba/smb.conf
  local pw; pw="$(cred_field Samba password)"; [ -n "$pw" ] || pw="$(newpw 8)"
  printf '%s\n%s\n' "$pw" "$pw" | sudo smbpasswd -s -a "$USER" >/dev/null && sudo smbpasswd -e "$USER" >/dev/null
  cred "Samba" "(network drives)   \\\\${IP:-server}\\Homelab  \\Public  \\SafeBox   user: $USER   password: $pw"
  sudo systemctl enable --now smbd >/dev/null 2>&1; sudo systemctl restart smbd
  [ "$UFW" = 1 ] && [ -n "$SUBNET" ] && sudo ufw allow from "$SUBNET" to any app Samba >/dev/null 2>&1 || true
  ok "samba: \\\\${IP:-server}\\Homelab, \\Public, \\SafeBox (login in $CRED)"
}

setup_vm() {  # unattended Linux VM: Debian cloud image + cloud-init, GUI on loopback VNC, WebUI start/check
  if ! command -v qemu-system-x86_64 >/dev/null || ! command -v qemu-img >/dev/null || ! command -v genisoimage >/dev/null; then
    retry sudo_apt update >/dev/null 2>&1 || true
    retry sudo_apt install -y qemu-system-x86 qemu-utils genisoimage >/dev/null 2>&1 \
      || { warn "vm: could not install QEMU / genisoimage"; return 0; }
  fi
  mkdir -p "$DEST/tools"
  if [ -f "$PACK/tools/vm/install-vm.sh" ]; then
    install -m 755 "$PACK/tools/vm/install-vm.sh" "$DEST/tools/install-vm.sh"
  fi
  # use the agent's own installer so it writes to the same config folder the WebUI reads
  (cd "$DEST/agent" && python3 - <<'PY'
import json, sys
import server_config as sc, vm
cfg = dict(sc.CFG.get("vm") or {})
v = vm.LinuxVM(sc.CONFIG_PATH.parent / "vm", port=int(cfg.get("port", 5911)),
               memory=int(cfg.get("memory", 2048)), cpus=int(cfg.get("cpus", 2)),
               disk_gb=int(cfg.get("disk_gb", 24)))
r = v.install(timeout=300)
print(json.dumps(r, indent=2))
sys.exit(0 if r.get("ready") or not r.get("error") else 1)
PY
  ) && ok "vm: installed - WebUI check: GET /v1/screen/vm/check; recheck: bash $DEST/tools/install-vm.sh --check" \
     || warn "vm: first boot didn't finish - see WebUI /v1/screen (vm.install); recheck: bash $DEST/tools/install-vm.sh --check"
}

run_part() {  # run_part name function
  has "$1" || return 0
  bold "Optional: $1"
  "$2" || warn "$1: something went wrong (see above)"
}
run_part network setup_network
run_part ethernet-only setup_ethernet_only
run_part desktop setup_desktop
run_part penmount setup_penmount
run_part clamav setup_clamav
run_part kicad setup_kicad
run_part devtools setup_devtools
run_part claude setup_claude
run_part firefox setup_firefox
run_part convert setup_convert
run_part thumbs setup_thumbs
run_part lora setup_lora
run_part powercap setup_powercap
run_part safebox setup_safebox
run_part vault setup_vault
run_part samba setup_samba
run_part steam setup_steam
run_part vm setup_vm

CLOUD="$DEST/agent/cloud"
# Paperless' inbox is the "Paperless" folder of your Homelab account in the cloud folder.
ACCT="$USER"; set -- "$CLOUD"/*/; [ "$#" -eq 1 ] && [ -d "$1" ] && ACCT="$(basename "$1")"
INBOX="$CLOUD/$ACCT/Paperless"
WANT_DOCKER=0; for s in $DOCKER_SET; do has "$s" && WANT_DOCKER=1; done
if [ "$WANT_DOCKER" = 1 ]; then
  bold "Docker services"
  if [ ! -d "$PACK/services" ]; then
    warn "the services/ folder is not in this pack - skipping the Docker services"
  else
    if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 && ! sudo docker compose version >/dev/null 2>&1; then
      retry sudo_apt install -y docker.io docker-compose-v2 >/dev/null 2>&1 && ok "Docker installed" \
        || warn "could not install Docker (docker.io + docker-compose-v2) - is the internet connected?"
    fi
    sudo systemctl enable --now docker >/dev/null 2>&1 || true
    id -nG "$USER" | grep -qw docker || { sudo usermod -aG docker "$USER" && ok "you can use docker without sudo after your next login"; }
    if DK compose version >/dev/null 2>&1; then
      mkdir -p "$SV"; chmod 755 "$SV"
      run_part adguard setup_adguard
      run_part immich setup_immich
      run_part paperless setup_paperless
      run_part qbittorrent setup_qbittorrent
      run_part jellyfin setup_jellyfin
      run_part homeassistant setup_homeassistant
      run_part forgejo setup_forgejo
      run_part mqtt setup_mqtt
      run_part ring setup_ring
      run_part arr setup_arr
      run_part kiwix setup_kiwix
      run_part vpn setup_vpn
      if [ "$UFW" = 1 ] && [ -n "$SUBNET" ]; then
        for p in 53/udp 53/tcp 3003/tcp 2283/tcp 8000/tcp 8085/tcp 8096/tcp 7359/udp 8123/tcp 6052/tcp 3005/tcp 2222/tcp 10200/tcp 10300/tcp 10400/tcp 1883/tcp 8554/tcp 55123/tcp 9696/tcp 7878/tcp 8989/tcp 8686/tcp 5299/tcp 8288/tcp; do sudo ufw allow from "$SUBNET" to any port "${p%/*}" proto "${p#*/}" >/dev/null || true; done
        sudo ufw allow 6881 >/dev/null || true
        ok "firewall: service ports open to $SUBNET"
      fi
      # Hand the services' addresses and keys to the agent (Immich, Paperless, AdGuard, torrents, Jellyfin, HA, Forgejo pages).
      if [ -s "$INTEG" ]; then
        (cd "$DEST/agent" && "$PY" agent.py integrations-import "$INTEG" >/dev/null 2>&1) && ok "agent: integrations imported from $INTEG" \
          || warn "agent: could not import $INTEG - run:  cd $DEST/agent && $PY agent.py integrations-import $INTEG"
      fi
      ok "logins are in $CRED (only you can read it)"
    else
      warn "Docker is not working - skipping the Docker services. Run this script again later."
    fi
  fi
fi
run_part tailscale setup_tailscale
run_part ollama setup_ollama

# Settings added above (library, screen, dns, local_ai) only count after a restart of the agent.
bold "Restarting the agent with the new settings"
sudo systemctl restart homelab-agent.service && ok "homelab-agent restarted" || warn "could not restart homelab-agent"

bold "Done."
echo "  At home:  http://${IP:-this-machine}:$PORT"
[ "$MODE" = restore ] && echo "  This machine is now your old server again (same name, accounts and keys); paired devices keep working."
[ "$MODE" = fresh ] && echo "  New server: pair your phone with  cd $DEST/agent && ./pair.sh   (or the QR code on the web page)."
if [ -s "$CRED" ]; then echo "  Logins for the extra services: $CRED"; fi
if [ ${#TODO[@]} -gt 0 ] || [ ${#WARNINGS[@]} -gt 0 ]; then
  echo
  echo "  Still yours to do:"
  for t in "${TODO[@]}"; do echo "   - $t"; done
  echo "   - Everything only you can do (BIOS, router, Cloudflare, Tailscale, ...): docs/OWNER-TODO-GUIDE.md"
  if [ ${#WARNINGS[@]} -gt 0 ]; then echo; echo "  Warnings from this run:"; for w in "${WARNINGS[@]}"; do echo "   ! $w"; done; fi
fi
echo "  Manual downloads this script cannot do:  bash $PACK/install-everything.sh --manual"
