#!/usr/bin/env bash
# Installs Homelab on Ubuntu or Debian (and what is built on them, version 22.04 / 12 or newer).
#
#   bash install-homelab-linux.sh            asks which parts you want
#   bash install-homelab-linux.sh --yes      asks nothing, takes the usual parts
#   bash install-homelab-linux.sh --none     only Homelab itself, without Docker services
#   bash install-homelab-linux.sh --help     every option
#
# homelab-linux.zip is taken from this folder when it is there, otherwise from GitHub. Safe to run again.
set -euo pipefail
FROM="${HOMELAB_FROM:-https://github.com/mookydi216/Homelab/releases/latest/download}"; ZIP="${HOMELAB_ZIP:-homelab-linux.zip}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || pwd)"; PACK="$HOME/homelab-install"
die() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" -ne 0 ] || die "run it as your normal user, without sudo. It asks for the password itself."
command -v apt-get >/dev/null || die "this works on Ubuntu, Debian and systems built on them."
[ -d /run/systemd/system ] || die "systemd is not running here, and Homelab needs it to start by itself."
command -v sudo >/dev/null || die "sudo is missing. As root: apt install sudo, then add your user to the sudo group."
case "$(uname -m)" in x86_64|aarch64) ;; *) die "a 64 bit computer is needed." ;; esac
[ "$(df --output=avail -BG "$HOME" | tail -1 | tr -dc 0-9)" -ge 6 ] || die "less than 6 GB are free in $HOME."
need=(); for p in curl unzip python3; do command -v $p >/dev/null || need+=("$p"); done
[ -f /etc/ssl/certs/ca-certificates.crt ] || need+=(ca-certificates)
if [ ${#need[@]} -gt 0 ]; then echo "Installing: ${need[*]}"; sudo apt-get update -qq; sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${need[@]}" >/dev/null; fi
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
if [ -f "$HERE/install-everything.sh" ] && [ -d "$HERE/agent" ]; then PACK="$HERE"       # started inside the unpacked zip
else
  if [ -f "$HERE/$ZIP" ]; then echo "Using $HERE/$ZIP"; cp "$HERE/$ZIP" "$work/$ZIP"
  else
    echo "Downloading Homelab..."
    curl -fL --retry 5 --retry-delay 3 --progress-bar -o "$work/$ZIP" "$FROM/$ZIP" || die "the download did not work. Is there internet? You can also put $ZIP beside this script."
    curl -fsSL --retry 5 -o "$work/SHA256SUMS" "$FROM/SHA256SUMS" || die "the list of checksums could not be fetched."
    (cd "$work" && grep "  $ZIP\$" SHA256SUMS | sha256sum -c - >/dev/null 2>&1) || die "the download arrived damaged. Try again."
  fi
  unzip -q "$work/$ZIP" -d "$work/new" || die "$ZIP can't be unpacked."
  [ -f "$work/new/homelab/install-everything.sh" ] || die "$ZIP is not a Homelab package."
  [ -f "$PACK/install.conf" ] && cp "$PACK/install.conf" "$work/new/homelab/"
  rm -rf "$PACK.old"; [ -d "$PACK" ] && mv "$PACK" "$PACK.old"; mv "$work/new/homelab" "$PACK"; rm -rf "$PACK.old"
fi
rm -rf "$work"; exec bash "$PACK/install-everything.sh" "$@"
