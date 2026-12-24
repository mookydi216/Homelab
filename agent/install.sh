#!/usr/bin/env bash
# Homelab Watch agent: one-time install on an Ubuntu / Debian server.
# Run as your normal user (not root). Uses sudo for the system parts, which are:
#   - a systemd service that runs the agent as you, at boot
#   - a sudoers rule allowing ONLY `systemctl suspend|reboot|poweroff` without a password
#   - Wake-on-LAN switched on for the network card, at every boot
#   - your user added to the `docker` group (if Docker is installed)
#   - a firewall rule for the agent's port from your LAN only (if ufw is active)
# Safe to re-run: a re-run only repairs and updates the program, then asks two things (how to reach
# this server away from home, and whether to make a NEW master control code). Passwords, accounts and
# settings stay as they are.
#   --features   also ask the optional-feature questions again (web UI, strict security, Steam, ...)
#   --yes        ask nothing: take the default answer everywhere (for scripts and CI)
#   --tunnel=none|quick|https://...   how devices reach this server away from home, without asking
#   --web-password=...                set the browser UI password without asking
#   --web-user=...                    the admin username for that sign-in (default: admin)
# It exits with an error when the self-check at the end finds a problem.
set -euo pipefail
YES=0; FEATURES=0; TUNNEL_ARG=""; WEBPW_ARG=""; WEBUSER_ARG=""
for arg in "$@"; do
  case "$arg" in
    --yes|-y) YES=1 ;;
    --features) FEATURES=1 ;;
    --tunnel=*) TUNNEL_ARG="${arg#--tunnel=}" ;;
    --web-password=*) WEBPW_ARG="${arg#--web-password=}" ;;
    --web-user=*) WEBUSER_ARG="${arg#--web-user=}" ;;
    *) echo "unknown option: $arg (use --yes, --features, --tunnel=..., --web-password=... or --web-user=...)"; exit 2 ;;
  esac
done
case "$TUNNEL_ARG" in
  ""|none|quick|https://*) ;;
  *) echo "--tunnel must be none, quick or an https:// address"; exit 2 ;;
esac
cd "$(dirname "$0")"
DIR="$(pwd)"
FIRST=0; [ -f security.json ] || FIRST=1      # the server has never run here
ME="$(id -un)"
VENV="$HOME/.venvs/homelab-agent"
BIN="$HOME/.local/bin"

bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '\033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '\033[33m! %s\033[0m\n' "$*"; }
# No download may hang for ever: give up when nothing connects, or when almost nothing arrives for a minute.
curl() { command curl --connect-timeout 20 --speed-limit 500 --speed-time 60 "$@"; }
# Every question goes through ask, so --yes can answer all of them with the default (Enter).
ask() {  # ask VAR "prompt" [-s]
  local __v=""
  if [ "$YES" = 1 ]; then echo "$2(default)"
  elif [ "${3:-}" = -s ]; then read -r -s -p "$2" __v; echo
  else read -r -p "$2" __v; fi
  printf -v "$1" '%s' "$__v"
}
yes_no() { local a; ask a "  $1 [y/N] "; [[ "$a" =~ ^[Yy] ]]; }
# Set or replace a top-level key in config.toml (also replaces a commented-out placeholder; new keys go
# before the first [[table]] so they stay top-level). Same rules as Set-TomlKey in install-windows.ps1.
set_key() {
  python3 - "$DIR/config.toml" "$1" "$2" <<'EOF'
import re, sys
path, key, value = sys.argv[1:]
lines = open(path).read().splitlines()
pat = re.compile(r"^\s*#?\s*" + re.escape(key) + r"\s*=")
line = f"{key} = {value}"
hits = [i for i, l in enumerate(lines) if pat.match(l)]
if hits:
    lines[hits[0]] = line
    for i in reversed(hits[1:]):
        if not lines[i].lstrip().startswith("#"):
            del lines[i]
else:
    at = next((i for i, l in enumerate(lines) if l.lstrip().startswith("[[")), len(lines))
    lines.insert(at, line)
open(path, "w").write("\n".join(lines) + "\n")
EOF
}
toml_str() { python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$1"; }

# Choose how this server is reached away from home. Offered on a fresh install AND on a re-run, so a
# quick tunnel can be upgraded to a permanent address later without hand-editing config.toml.
configure_tunnel() {
  echo
  echo "  Access away from home:"
  echo "    1) Home Wi-Fi only"
  echo "    2) Your own permanent domain via a Cloudflare named tunnel"
  echo "    3) Tailscale (a fixed https://...ts.net address)"
  echo "    4) Free Cloudflare quick tunnel (address changes on restart)"
  ask CHOICE "  Choose [1-4] (Enter = keep current): "
  case "$CHOICE" in
    2)
      echo "  In Cloudflare: Zero Trust -> Networks -> Tunnels -> Create a tunnel (cloudflared),"
      echo "  add a public hostname pointing to http://localhost:8791, then paste below."
      ask DOMAIN "  Your domain (e.g. homelab.example.com): "
      ask TTOKEN "  Cloudflare tunnel token (eyJ...): "
      DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN%/}"
      set_key tunnel '"named"'
      set_key tunnel_token "$(toml_str "$TTOKEN")"
      set_key public_url "$(toml_str "https://$DOMAIN")"
      ok "permanent address: https://$DOMAIN"
      ;;
    3)
      ask TSURL "  Your Tailscale HTTPS address (https://...ts.net): "
      set_key tunnel "$(toml_str "${TSURL%/}")"
      ok "Tailscale address: ${TSURL%/}"
      ;;
    4) set_key tunnel '"quick"'; ok "quick tunnel (free; the current address is in $DIR/tunnel-url.txt)" ;;
    1) set_key tunnel '"none"'; ok "home Wi-Fi only" ;;
    *) echo "  (kept the current setting)" ;;
  esac
}

# Optional features, so everything is easy to switch on at install time (same as the Windows installer).
configure_features() {
  bold "Optional features (turn on what you want)"
  echo "  Browser web UI: open the tunnel address in any browser and sign in to control this server."
  echo "  (Every sign-in also needs an Approve on your manager phone/watch.)"
  if yes_no "Set a web UI password now (blank = leave the browser UI off)?"; then
    ask WP "    Web UI password: " -s
    set_key web_password "$(toml_str "$WP")"
    if [ -n "$WP" ]; then
      # The admin account's name (owner request: "custom admin account name"); Enter keeps "admin".
      local WU=""
      while :; do
        ask WU "    Admin username for the sign-in (Enter = admin): "
        WU="${WU#"${WU%%[![:space:]]*}"}"; WU="${WU%"${WU##*[![:space:]]}"}"  # trim
        if [ -z "$WU" ] || [[ "$WU" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$ ]]; then break; fi
        echo "    Use 1-32 letters, digits, '.', '-' or '_' (starting with a letter or digit)."
      done
      if [ -n "$WU" ]; then set_key web_user "$(toml_str "$WU")"; fi
      ok "Web UI enabled - sign in as '${WU:-admin}'"
    fi
  fi
  # Strict security: only phones/watches holding their OWN key (handed out at pairing) may connect;
  # the shared token stops working over the network, and lockdown is enforced.
  echo "  Strict security: only devices paired with their own key can connect, and lockdown is enforced."
  local strict=0 a
  if [ "${JUST_CREATED:-0}" = 1 ]; then
    ask a "  Turn strict security on (recommended for a new install)? [Y/n] "; [[ "$a" =~ ^[Nn] ]] || strict=1
  else
    echo "  (Phones/watches get their own key automatically the first time the new app connects;"
    echo "   turn this on after they have all connected once, or pair them again afterwards.)"
    yes_no "Turn strict security on?" && strict=1
  fi
  if [ "$strict" = 1 ]; then set_key security_enforce true; ok "Strict security ON"
  else set_key security_enforce false; echo "  Strict security off (turn on later by re-running ./install.sh)."; fi
  if command -v claude >/dev/null; then
    if yes_no "Enable 'Ask Claude' using Claude Code on this server?"; then set_key claude true; ok "Ask Claude enabled"
    else set_key claude false; fi
  else
    set_key claude false
    echo "  Ask Claude (local): Claude Code isn't installed here (https://claude.com/claude-code)."
  fi
  if grep -Eq '^\s*claude_bridge\s*=\s*"\S' config.toml; then
    ok "Ask Claude is ON via the Claude-watch bridge (same sessions as the watch)."
  elif yes_no "Use 'Ask Claude' via a Claude-watch bridge (Claude Code running elsewhere)?"; then
    ask BURL "    Bridge URL (Enter = http://127.0.0.1:8787): "
    ask BTOK "    Bridge token (from the bridge's config.toml): "
    set_key claude_bridge "$(toml_str "${BURL:-http://127.0.0.1:8787}")"
    set_key claude_bridge_token "$(toml_str "$BTOK")"
    ok "Ask Claude via bridge enabled"
  fi
  if yes_no "Set up Steam (friends online + game library)?"; then
    ask SK "    Steam API key (https://steamcommunity.com/dev/apikey): "
    ask SID "    Your SteamID64 (17 digits; https://steamid.io): "
    set_key steam_api_key "$(toml_str "$SK")"; set_key steam_id "$(toml_str "$SID")"
    ok "Steam configured"
  fi
  if yes_no "Watch a backup folder (alert if it gets too old)?"; then
    while :; do
      ask BN "    A name (e.g. Photos): "
      ask BP "    Folder to watch (e.g. /srv/backups/photos): "
      ask BH "    Alert if the newest file is older than N hours (e.g. 26): "
      printf '\n[[backups]]\nname = %s\npath = %s\nmax_age_hours = %s\n' "$(toml_str "$BN")" "$(toml_str "$BP")" "${BH:-26}" >> config.toml
      ok "watching backup: $BN"
      yes_no "Add another backup?" || break
    done
  fi
  if yes_no "Add a button that runs a command from the watch?"; then
    while :; do
      ask AN "    Button name (e.g. Update packages): "
      ask AR "    Shell command (e.g. sudo apt-get update): "
      printf '\n[[actions]]\nname = %s\nrun = %s\n' "$(toml_str "$AN")" "$(toml_str "$AR")" >> config.toml
      ok "added button: $AN"
      yes_no "Add another button?" || break
    done
  fi
  echo "  (Services to watch: list systemd units in services = [...] in config.toml.)"
  # Instant push alerts (F1): this server is its own push server; the phone's ntfy app connects to it.
  ask a "  Instant push alerts on the phone, without Google (your phone's ntfy app connects to this server)? [Y/n] "
  if [[ "$a" =~ ^[Nn] ]]; then set_key push false; else set_key push true; fi
  # Backups (F2) run restic, a separate program.
  if ! command -v restic >/dev/null && yes_no "Backups of folders and the cloud, to a USB drive or online (installs restic, about 25 MB)?"; then
    WANT_RESTIC=1
  fi
  # Videos in the gallery: thumbnails and converting need ffmpeg (I13).
  if ! command -v ffmpeg >/dev/null && yes_no "Video thumbnails and converting in the gallery (installs ffmpeg, about 100 MB)?"; then
    WANT_FFMPEG=1
  fi
  # Local AI (owner request, 2026-11-09): a small LLM, fully on this machine, for the book reader's
  # "smart reading plan" and future local-AI features (Pillar A). Models run a few GB, so this is
  # off by default and picks whichever drive has the most room - see install_ollama below.
  if ! command -v ollama >/dev/null && yes_no "Local AI model for smarter audiobook reading plans and future local-AI features (installs Ollama, picks your drive with the most free space)?"; then
    WANT_OLLAMA=1
  fi
}

# Ollama (optional, local AI): a small LLM that runs fully on this machine, no cloud involved.
# Models can be several GB, so this points OLLAMA_MODELS at whichever MOUNTED filesystem has the
# most free space - if that isn't the root filesystem, model downloads never touch it - and refuses
# outright if nothing on the machine has at least 3 GB free. After installing, pulls a small default
# model (llama3.2:3b, ~2 GB) only if that still leaves at least 3 GB free afterwards; otherwise
# leaves Ollama installed but un-pulled, with instructions, rather than risk filling the disk.
install_ollama() {
  command -v ollama >/dev/null && { ok "Ollama already installed"; return; }
  local best="" best_avail=0 avail target
  while read -r avail target; do
    case "$target" in /dev|/dev/*|/run|/run/*|/sys|/sys/*|/proc|/proc/*|/boot|/boot/*) continue ;; esac
    if [ "$avail" -gt "$best_avail" ]; then best_avail=$avail; best=$target; fi
  done < <(df --output=avail,target -B1 2>/dev/null | tail -n +2)
  if [ -z "$best" ] || [ "$best_avail" -lt 3221225472 ]; then
    warn "not enough free disk space anywhere (need at least 3 GB) - skipping Ollama"
    return
  fi
  curl -fsSL https://ollama.com/install.sh | sh
  command -v ollama >/dev/null || { warn "Ollama's install script finished but ollama wasn't found on PATH"; return; }
  if [ "$best" != "/" ]; then
    local models_dir="$best/ollama-models"
    sudo mkdir -p "$models_dir" && sudo chown "$ME:$ME" "$models_dir"
    sudo mkdir -p /etc/systemd/system/ollama.service.d
    printf '[Service]\nEnvironment="OLLAMA_MODELS=%s"\n' "$models_dir" | sudo tee /etc/systemd/system/ollama.service.d/override.conf >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl restart ollama 2>/dev/null || true
    export OLLAMA_MODELS="$models_dir"
  fi
  local free_now
  free_now=$(df --output=avail -B1 "${OLLAMA_MODELS:-$best}" 2>/dev/null | tail -1)
  if [ "${free_now:-0}" -ge 5368709120 ]; then
    ollama pull llama3.2:3b >/dev/null 2>&1 \
      && ok "Ollama + llama3.2:3b installed (local AI)" \
      || warn "Ollama installed, but pulling the default model failed - try 'ollama pull llama3.2:3b' by hand"
  else
    ok "Ollama installed (local AI) - not enough free room to also pull a model yet; run 'ollama pull llama3.2:3b' once you free some space"
  fi
}
[ "$(id -u)" -ne 0 ] || { echo "Run as your normal user, not root."; exit 1; }

bold "1/5  Packages"
need=()
command -v python3 >/dev/null || need+=(python3)
python3 -c 'import venv, ensurepip' 2>/dev/null || need+=(python3-venv)
command -v curl >/dev/null || need+=(curl)
command -v ethtool >/dev/null || need+=(ethtool)        # Wake-on-LAN setup
command -v ip >/dev/null || need+=(iproute2)            # which network card is in use
command -v smartctl >/dev/null || need+=(smartmontools)  # disk health (SMART) on the watch/phone
command -v arp >/dev/null || need+=(net-tools)          # nicer names in the network map
command -v sensors >/dev/null || need+=(lm-sensors)     # temperatures where the chip exposes them
command -v bwrap >/dev/null || need+=(bubblewrap)       # the sandbox of the PortMaster agent
command -v 7z >/dev/null || need+=(p7zip-full)          # unpacking games for PortMaster
if [ ${#need[@]} -gt 0 ]; then
  echo "  installing: ${need[*]}"
  sudo apt-get update -qq && sudo apt-get install -y "${need[@]}"
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || { echo "Python 3.11+ needed"; exit 1; }
ok "python3, venv, curl, ethtool, smartmontools, net-tools, lm-sensors"

bold "2/5  Agent"
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q -r requirements.txt
# setup-server.py may have just written config.toml for us: that still counts as a fresh install.
[ "${HOMELAB_FRESH:-0}" = 1 ] && JUST_CREATED=1
if [ ! -f config.toml ]; then
  sed "s/^name = \"homelab\"/name = \"$(hostname)\"/" config.example.toml > config.toml
  set_key token "\"$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')\""

  JUST_CREATED=1
  if [ -z "$TUNNEL_ARG" ]; then
    echo "  How should the watch/phone/pen reach this server away from home? (Enter = free quick tunnel)"
    configure_tunnel
  fi
fi
if [ "${JUST_CREATED:-0}" = 1 ] || [ "$FEATURES" = 1 ]; then
  configure_features
fi
if [ "${WANT_RESTIC:-0}" = 1 ]; then
  sudo apt-get install -y restic >/dev/null && ok "restic (backups)" || warn "couldn't install restic (optional)"
fi
if [ "${WANT_FFMPEG:-0}" = 1 ]; then
  sudo apt-get install -y ffmpeg >/dev/null && ok "ffmpeg (video thumbnails and converting)" || warn "couldn't install ffmpeg (optional)"
fi
if [ "${WANT_OLLAMA:-0}" = 1 ]; then
  install_ollama
fi
if [ -n "$TUNNEL_ARG" ]; then
  set_key tunnel "$(toml_str "${TUNNEL_ARG%/}")"; ok "away from home: $TUNNEL_ARG"
elif [ "${JUST_CREATED:-0}" != 1 ]; then
  CUR="$(grep -m1 -E '^\s*tunnel\s*=' config.toml || true)"
  if yes_no "Change how you reach this server away from home? (now: ${CUR:-?})"; then configure_tunnel; fi
fi
[ -n "$WEBPW_ARG" ] && set_key web_password "$(toml_str "$WEBPW_ARG")" && ok "Web UI password set"
[ -n "$WEBUSER_ARG" ] && set_key web_user "$(toml_str "$WEBUSER_ARG")" && ok "Web UI admin username: $WEBUSER_ARG"
chmod 600 config.toml
ok "installed in $VENV, settings in $DIR/config.toml"
# Newest phone / watch / Watch Finder apps, so paired devices can update themselves over the connection.
if ls ../apks/*.apk >/dev/null 2>&1; then
  mkdir -p apps && cp -f ../apks/*.apk apps/ && ok "app updates ready for your devices ($DIR/apps)"
fi
# The desktop app updates itself from apps/desktop (only changed files are fetched).
if [ -f ../desktop/homelab_desktop.py ]; then
  rm -rf apps/desktop && mkdir -p apps/desktop
  (cd ../desktop && tar --exclude=.venv --exclude=__pycache__ -cf - .) | (cd apps/desktop && tar -xf -)
fi

if ! command -v cloudflared >/dev/null && [ ! -x "$BIN/cloudflared" ]; then
  case "$(uname -m)" in
    x86_64) CF=cloudflared-linux-amd64 ;; aarch64|arm64) CF=cloudflared-linux-arm64 ;; armv7l) CF=cloudflared-linux-arm ;;
    *) CF="" ;;
  esac
  if [ -n "$CF" ]; then
    mkdir -p "$BIN"
    if curl -fsSL --retry 3 --retry-delay 5 -o "$BIN/cloudflared.part" "https://github.com/cloudflare/cloudflared/releases/latest/download/$CF"; then
      chmod +x "$BIN/cloudflared.part" && mv "$BIN/cloudflared.part" "$BIN/cloudflared"
      ok "cloudflared (for access away from home)"
    else rm -f "$BIN/cloudflared.part"; warn "cloudflared could not be fetched (only needed for access away from home): run this again later"; fi
  fi
fi

bold "3/5  Power, Docker and SSH permissions"
SUDOERS=/etc/sudoers.d/homelab-watch
SYSTEMCTL="$(command -v systemctl)"
TMP="$(mktemp)"
SMARTCTL="$(command -v smartctl || echo /usr/sbin/smartctl)"
# sudo-rs (Ubuntu 25.10 and newer) refuses wildcards in a command's arguments, so "/dev/*" and
# "*.service" make the whole file invalid there. Found on a real install, 2026-11-12: the rule was
# silently never installed while this script still said ok. With sudo-rs every disk and every unit
# gets its own exact line instead (re-run this installer after adding a disk or a service).
SUDO_RS=0; sudo --version 2>/dev/null | grep -qi 'sudo-rs' && SUDO_RS=1
{
  printf '%s ALL=(root) NOPASSWD: %s suspend, %s reboot, %s poweroff\n' "$ME" "$SYSTEMCTL" "$SYSTEMCTL" "$SYSTEMCTL"
  # Disk health (read-only SMART data).
  printf '%s ALL=(root) NOPASSWD: %s --scan-open -j\n' "$ME" "$SMARTCTL"
  # "Enable SSH" from the phone app's Manager -> SSH screen (install + start OpenSSH Server, nothing else).
  printf '%s ALL=(root) NOPASSWD: /usr/bin/apt-get install -y openssh-server, %s enable --now ssh.service, %s enable --now sshd.service\n' "$ME" "$SYSTEMCTL" "$SYSTEMCTL"
  # Service buttons: this server's own two units, plus the ones listed in services = [...].
  UNITS="homelab-agent.service homelab-tunnel.service $(python3 - <<'PY' 2>/dev/null || true
import tomllib
names = tomllib.load(open("config.toml", "rb")).get("services") or []
print(" ".join(n if n.endswith(".service") else n + ".service" for n in names if isinstance(n, str) and n.replace("-", "").replace("_", "").replace(".", "").replace("@", "").isalnum()))
PY
)"
  if [ "$SUDO_RS" = 1 ]; then
    # smartctl's own scan names an NVMe drive by its controller (/dev/nvme0), lsblk by its namespace (nvme0n1): allow both.
    for disk in $(lsblk -dno NAME 2>/dev/null | grep -E '^(sd|nvme|vd|mmcblk|hd)' | sed -E 'p; s/^(nvme[0-9]+)n[0-9]+$/\1/' | sort -u); do
      printf '%s ALL=(root) NOPASSWD: %s -j -a /dev/%s\n' "$ME" "$SMARTCTL" "$disk"
    done
    # Service buttons: this server's own two units, plus the ones listed in services = [...].
    for unit in $UNITS; do
      printf '%s ALL=(root) NOPASSWD: %s start %s, %s stop %s, %s restart %s\n' "$ME" "$SYSTEMCTL" "$unit" "$SYSTEMCTL" "$unit" "$SYSTEMCTL" "$unit"
    done
  else
    printf '%s ALL=(root) NOPASSWD: %s -j -a /dev/*\n' "$ME" "$SMARTCTL"
    # Service buttons: exact units only, never a wildcard (WKSSH-02).
    for unit in $UNITS; do
      printf '%s ALL=(root) NOPASSWD: %s start %s, %s stop %s, %s restart %s\n' "$ME" "$SYSTEMCTL" "$unit" "$SYSTEMCTL" "$unit" "$SYSTEMCTL" "$unit"
    done
  fi
} > "$TMP"
if sudo visudo -cf "$TMP" >/dev/null 2>&1 && sudo install -m 440 "$TMP" "$SUDOERS"; then
  ok "sleep / restart / shutdown, SMART reads, your listed services and SSH setup allowed without a password"
else
  warn "the no-password rule was NOT installed (sudo refused it): power buttons, SMART and service buttons will not work. Check: sudo visudo -cf $TMP"
fi
rm -f "$TMP"
if command -v docker >/dev/null; then
  if ! id -nG "$ME" | grep -w docker >/dev/null; then sudo usermod -aG docker "$ME"; fi
  ok "Docker access"
else
  warn "Docker isn't installed; the Docker section will be empty."
fi

bold "4/5  Wake-on-LAN"
IFACE="$(ip route get 1.1.1.1 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' || true)"   # no network right now: carry on without
if [ -n "$IFACE" ] && sudo ethtool "$IFACE" 2>/dev/null | grep "Supports Wake-on:.*g" >/dev/null; then
  sudo tee /etc/systemd/system/homelab-wol.service >/dev/null <<EOF
[Unit]
Description=Enable Wake-on-LAN on $IFACE (Homelab Watch)
After=network-online.target

[Service]
Type=oneshot
ExecStart=$(command -v ethtool) -s $IFACE wol g

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable --now homelab-wol.service >/dev/null
  ok "Wake-on-LAN on $IFACE ($(cat /sys/class/net/"$IFACE"/address)). Also enable it in the BIOS/UEFI."
else
  warn "The network card ${IFACE:-?} doesn't report Wake-on-LAN support (Wi-Fi cards usually don't)."
fi

# the commands the AI helpers are told to use for giving the owner a file
for f in "$DIR/../tools/send-to-phone" "$DIR/../tools/assistant/homelab-find"; do
  if [ -f "$f" ]; then install -D -m 755 "$f" "$BIN/$(basename "$f")"; fi
done

bold "5/5  Service"
sudo tee /etc/systemd/system/homelab-agent.service >/dev/null <<EOF
[Unit]
Description=Homelab Watch agent
After=network-online.target docker.service
Wants=network-online.target
# never give up restarting it (the default stops after 5 quick failures)
StartLimitIntervalSec=0

[Service]
User=$ME
WorkingDirectory=$DIR
Environment=PATH=$BIN:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ExecStart=$VENV/bin/python $DIR/agent.py
Restart=always
RestartSec=5
# A slow shutdown used to hold the phone "offline" for ~65 s. State is written as it changes, so
# forcing the remaining children down after 15 s is safe and makes a restart feel like a restart.
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
EOF
# The free quick tunnel runs as its own service, so restarting the agent keeps the same address. It runs
# `agent.py tunnel-service`, which starts cloudflared only while tunnel = "quick" (else it just exits).
sudo tee /etc/systemd/system/homelab-tunnel.service >/dev/null <<EOF
[Unit]
Description=Homelab quick tunnel (keeps its address when the agent restarts)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=$ME
WorkingDirectory=$DIR
Environment=PATH=$BIN:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ExecStart=$VENV/bin/python $DIR/agent.py tunnel-service
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable homelab-tunnel.service >/dev/null
# Keep a running tunnel (and its address) on a re-run; start it if it isn't running.
systemctl is-active --quiet homelab-tunnel.service || sudo systemctl start homelab-tunnel.service || true
sudo systemctl enable homelab-agent.service >/dev/null
sudo systemctl restart homelab-agent.service
PORT="$(sed -n 's/^port *= *\([0-9]*\).*/\1/p' config.toml)"; PORT="${PORT:-8791}"
SUBNET="$(ip -o -f inet addr show "$IFACE" 2>/dev/null | awk '{print $4}' | head -1 || true)"
if command -v ufw >/dev/null && sudo ufw status | grep "Status: active" >/dev/null; then
  sudo ufw allow from "$SUBNET" to any port "$PORT" proto tcp >/dev/null
  ok "firewall: port $PORT open to $SUBNET"
fi
for _ in $(seq 1 30); do curl -s -o /dev/null "http://127.0.0.1:$PORT/lan/hello" && break; sleep 1; done
ok "running (sudo systemctl status homelab-agent; logs: journalctl -u homelab-agent -f)"

bold "Self-check"
problems=()
"$VENV/bin/python" -c "import sys; sys.path.insert(0, '$DIR'); import fastapi, uvicorn, psutil, cryptography, access, portable, webui_server, bridge_client, library, locator, sshkeys" 2>/dev/null \
  || { warn "repairing Python dependencies..."; "$VENV/bin/pip" install -q -r requirements.txt; \
       "$VENV/bin/python" -c "import sys; sys.path.insert(0, '$DIR'); import fastapi, uvicorn, psutil, cryptography, access, portable, webui_server" 2>/dev/null || problems+=("python dependencies"); }
"$VENV/bin/python" -c "import PIL" 2>/dev/null || warn "Pillow missing: photo thumbnails/editor are off (pip install -r requirements.txt)."
if ! grep -Eq '^\s*tunnel\s*=\s*"none"' config.toml; then
  { command -v cloudflared >/dev/null || [ -x "$BIN/cloudflared" ]; } && ok "cloudflared OK" || problems+=("cloudflared (away-from-home tunnel)")
fi
curl -s -o /dev/null "http://127.0.0.1:$PORT/lan/hello" || problems+=("agent not answering on $PORT (journalctl -u homelab-agent -e)")
if [ ${#problems[@]} -eq 0 ]; then ok "Self-check passed - everything is set up."
else warn "Setup finished with issues: ${problems[*]}. Re-run ./install.sh to retry (finished parts are skipped)."; fi

bold "SSH server (optional - several people/devices can SSH in, each with their own key)"
if { command -v sshd >/dev/null || [ -x /usr/sbin/sshd ]; } && systemctl is-active --quiet ssh.service ssh.socket sshd.service 2>/dev/null; then
  ok "SSH server already running (add keys from the phone app: Manager -> SSH)"
elif [ "${JUST_CREATED:-0}" = 1 ] && yes_no "Install and start the SSH server now? (you can also do it later from the phone app)"; then
  { command -v sshd >/dev/null || [ -x /usr/sbin/sshd ]; } || sudo apt-get install -y openssh-server
  sudo systemctl enable --now ssh.service 2>/dev/null || sudo systemctl enable --now sshd.service
  if command -v ufw >/dev/null && sudo ufw status | grep "Status: active" >/dev/null; then
    sudo ufw allow from "$SUBNET" to any port 22 proto tcp >/dev/null && ok "firewall: SSH open to $SUBNET"
  fi
  ok "SSH server running"
fi

if [ "${JUST_CREATED:-0}" = 1 ]; then
  bold "Home password (optional - only for the portable 'pen')"
  echo "The pen client needs a home password (plus your phone/watch approval). Skip if you won't use it."
  if yes_no "Set a home password now?"; then "$VENV/bin/python" agent.py password
  else echo "  Set it later with:  $VENV/bin/python $DIR/agent.py password"; fi
fi

bold "Master control code (lockdown recovery)"
NEW_MASTER=1
# On its first start the server makes a code that only its log shows: a new owner gets a new one here, on the screen.
if [ "$FIRST" = 0 ] && "$VENV/bin/python" agent.py master 2>&1 | grep "is set" >/dev/null; then
  echo "A master control code is already set, and it keeps working."
  yes_no "Make a NEW master control code? (the current one keeps working if you say no)" || NEW_MASTER=0
fi
if [ "$NEW_MASTER" = 1 ]; then
  # The running agent reads the new code at once (no restart needed).
  CODE="$("$VENV/bin/python" agent.py master reset 2>&1 | grep -Eo '[0-9]{10,15}' | head -1 || true)"
  if [ -n "$CODE" ]; then
    printf '\n\033[33m============================================================\n'
    printf '   MASTER CONTROL CODE:  %s\n' "$CODE"
    printf '   WRITE THIS DOWN NOW. It ends "lockdown mode" from the\n   manager device. Make a new one any time with:\n'
    printf '     %s %s/agent.py master reset\n' "$VENV/bin/python" "$DIR"
    printf '============================================================\033[0m\n\n'
  else
    warn "Couldn't read the master control code. Get one with: $VENV/bin/python $DIR/agent.py master reset"
  fi
else
  ok "kept the current master control code"
fi

# A fresh install with no accounts yet offers the owner's own cloud account right away.
if [ "${JUST_CREATED:-0}" = 1 ] && [ "$YES" != 1 ] && "$VENV/bin/python" agent.py profile list 2>&1 | grep "No accounts yet" >/dev/null; then
  bold "Your cloud account"
  ask A "  Create your cloud account now (your own private cloud and photo backup)? [Y/n] "
  if ! [[ "$A" =~ ^[Nn] ]]; then
    ACCT=""
    while [ -z "$ACCT" ]; do ask ACCT "  Account name (letters and numbers, e.g. anna): "; ACCT="$(echo "$ACCT" | tr '[:upper:]' '[:lower:]' | xargs)"; done
    ask QUOTA "  Storage limit, e.g. 200GB (Enter = no limit): "
    if "$VENV/bin/python" agent.py profile add "$ACCT" cloud ${QUOTA:+--quota "$QUOTA"}; then
      ok "On the phone: Cloud -> Sign in -> $ACCT"
    else
      warn "No account was made. Add one any time with ./account.sh"
    fi
  fi
fi

if [ "${JUST_CREATED:-0}" != 1 ]; then
  echo
  echo "Your passwords, accounts and settings were kept. To change them later:"
  echo "  - passwords:          $VENV/bin/python $DIR/agent.py passwords   (web UI, pen, accounts, master code)"
  echo "  - optional features:  ./install.sh --features"
  echo "  - accounts:           ./account.sh"
  echo "  - everything else:    ./homelab.sh   (a numbered menu)"
  if yes_no "Set new passwords now?"; then "$VENV/bin/python" agent.py passwords; fi
fi

bold "Pair your watch / phone"
if [ "${JUST_CREATED:-0}" = 1 ] || yes_no "Show pairing words to add another phone/watch?"; then
  "$VENV/bin/python" agent.py pair || warn "Couldn't get pairing words; run ./pair.sh in a moment."
fi
echo "Pairing words any time:  ./pair.sh"
if ! command -v claude >/dev/null; then
  echo "For 'Ask Claude': install Claude Code (https://claude.com/claude-code) and run 'claude' once to log in."
fi
echo
ok "Done. The agent runs in the background as the homelab-agent service and starts with the server."
echo "  Menu of everything: ./homelab.sh    Commands: $VENV/bin/python $DIR/agent.py help"
echo "  Restart it: ./restart.sh    Is it up?: $VENV/bin/python $DIR/agent.py status"
echo "  Status: sudo systemctl status homelab-agent    Logs: journalctl -u homelab-agent -f"
echo "  Current tunnel address: cat $DIR/tunnel-url.txt    Uninstall: ./uninstall.sh"
if [ ${#problems[@]} -gt 0 ]; then
  warn "Not everything works yet: ${problems[*]}"
  exit 1
fi
