#!/usr/bin/env bash
# Installs Homelab inside WSL 2 on Windows 10 or 11. Run it in the Ubuntu (or Debian) window:
#
#   bash install-homelab-wsl.sh              asks which parts you want
#   bash install-homelab-wsl.sh --yes        asks nothing, takes the usual parts
#   bash install-homelab-wsl.sh --none       only Homelab itself
#
# No Ubuntu on this PC yet? Unpack homelab-wsl.zip in Windows and start "Install Homelab.cmd", it sets that up first.
# What a normal Linux PC has and WSL has not is left out: Wake-on-LAN, power limit, USB drives.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || pwd)"
die() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }
grep -qi microsoft /proc/version || [ -n "${HOMELAB_WSL_TEST:-}" ] || die "this is not WSL. On a Linux PC use install-homelab-linux.sh."
[ "$(id -u)" -ne 0 ] || die "run it as your normal user, without sudo. It asks for the password itself."
if [ ! -d /run/systemd/system ]; then
  case "$(uname -r)" in *WSL2*|*microsoft-standard*) ;; *) die "this is WSL 1. In Windows: wsl --set-version ${WSL_DISTRO_NAME:-Ubuntu} 2" ;; esac
  echo "Homelab needs systemd. Switching it on in /etc/wsl.conf (asks for your password)."
  sudo python3 - <<'P'
import configparser, pathlib, shutil
p = pathlib.Path("/etc/wsl.conf"); c = configparser.ConfigParser(); c.optionxform = str
if p.exists():
    shutil.copy2(p, "/etc/wsl.conf.before-homelab"); c.read(p)
if not c.has_section("boot"):
    c.add_section("boot")
c["boot"]["systemd"] = "true"
with p.open("w") as f:
    c.write(f, space_around_delimiters=False)
P
  printf '\nNow WSL has to start again:\n  1. In a Windows terminal:  wsl --shutdown\n  2. Open %s again and run this script once more.\n' "${WSL_DISTRO_NAME:-Ubuntu}"
  exit 3
fi
if [ -f "$HERE/linux.sh" ]; then L="$HERE/linux.sh"                       # inside the unpacked zip
elif [ -f "$HERE/install-homelab-linux.sh" ]; then L="$HERE/install-homelab-linux.sh"
else
  command -v curl >/dev/null || { sudo apt-get update -qq; sudo apt-get install -y -qq curl ca-certificates >/dev/null; }
  L="$(mktemp -d)/install-homelab-linux.sh"
  curl -fsSL --retry 5 -o "$L" "${HOMELAB_FROM:-https://github.com/mookydi216/Homelab/releases/latest/download}/install-homelab-linux.sh" || die "the download did not work. Is there internet?"
  [ -f "$HERE/homelab-wsl.zip" ] && cp "$HERE/homelab-wsl.zip" "$(dirname "$L")/"
fi
export HOMELAB_ZIP=homelab-wsl.zip
rc=0; bash "$L" --without=network,ethernet-only,powercap,penmount,lora "$@" || rc=$?
[ $rc = 0 ] || die "the installation ended with a problem (code $rc), see above. It can be run again."
W="$HOME/homelab-install/windows"; [ -d "$W" ] || W="$HERE/windows"
PS="$(command -v powershell.exe || echo /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe)"
if [ -f "$W/windows-side.ps1" ] && [ -x "$PS" ] && [ -z "${HOMELAB_NO_WINDOWS:-}" ]; then
  printf '\nThe Windows side: let phones on your Wi-Fi reach Homelab and start it when you sign in. Windows asks for permission.\n'
  "$PS" -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w "$W/windows-side.ps1")" -Distro "${WSL_DISTRO_NAME:-Ubuntu}" </dev/null \
    || echo "That part did not work. Run it later in Windows: $(wslpath -w "$W/windows-side.ps1")"
else echo "The Windows side was not set up; run windows/windows-side.ps1 from the zip in Windows."; fi
