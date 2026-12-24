#!/usr/bin/env bash
# Make the "Homelab" network drive (\\server\Homelab, O: on the Windows PCs) show everything:
# films, series + anime, books (+ manga + audiobooks), music, downloads, YouTube, pictures, Public, SafeBox,
# next to the cloud folders it already had (MyPhone, Paperless - same paths as before).
#
# How: /srv/homelab-drive holds bind mounts of the real folders (nothing is copied or moved; one file, one place).
# The drive's root is read-only (files go inside a folder); every folder is read/write like before.
# Kept out of ~/homelab/agent/cloud on purpose: Immich, the files index and cloud quotas walk that folder.
#
#   sudo bash tools/samba-everything.sh          # set up (safe to run again)
#   sudo bash tools/samba-everything.sh --undo   # back to the old drive (cloud/owner only)
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
U="${SUDO_USER:-}"; [ -n "$U" ] && [ "$U" != root ] || { echo "run it with sudo from your own account"; exit 1; }
H="$(getent passwd "$U" | cut -d: -f6)"; ROOT=/srv/homelab-drive; CONF=/etc/samba/homelab-shares.conf
TAG="# homelab-drive"
declare -A MAP=(
  [Films]="$H/Movies"
  ["Series and Anime"]="$H/TV"
  [Books]="$H/Books"
  [Music]="$H/Music"
  [Downloads]="$H/Downloads/torrents"
  [YouTube]="$H/YouTube"
  [Pictures]="$H/Pictures"
  [Public]="$H/Public"
  [SafeBox]="$H/SafeBox"
  [MyPhone]="$H/homelab/agent/cloud/$U/MyPhone"
  [Paperless]="$H/homelab/agent/cloud/$U/Paperless"
)

if [ "${1:-}" = --undo ]; then
  for n in "${!MAP[@]}"; do mountpoint -q "$ROOT/$n" && umount "$ROOT/$n"; done
  sed -i "/$TAG\$/d" /etc/fstab
  sed -i "s#^   path = $ROOT\$#   path = $H/homelab/agent/cloud/$U#" "$CONF"
  systemctl daemon-reload; systemctl reload smbd
  echo "Undone: \\\\Homelab is cloud/$U again."; exit 0
fi

cp -n /etc/fstab /etc/fstab.before-homelab-drive
cp -n "$CONF" "$CONF.before-homelab-drive"
mkdir -p "$ROOT"; chown root:root "$ROOT"; chmod 755 "$ROOT"
for n in "${!MAP[@]}"; do
  src=${MAP[$n]}; [ -d "$src" ] || { echo "skip $n (no $src)"; continue; }
  mkdir -p "$ROOT/$n"
  esc_src=${src// /\\040}; esc_dst=${ROOT// /\\040}/${n// /\\040}
  grep -qF "$esc_dst " /etc/fstab || echo "$esc_src $esc_dst none bind,nofail,x-systemd.requires-mounts-for=$src 0 0 $TAG" >> /etc/fstab
  mountpoint -q "$ROOT/$n" || mount --bind "$src" "$ROOT/$n"
  echo "  $n -> $src"
done
# Point the existing Homelab share at the new root (only the path line of [Homelab] changes).
awk -v root="$ROOT" '/^\[/{s=($0=="[Homelab]")} s && /^   path = /{$0="   path = " root} s && /^   comment = /{$0="   comment = Homelab - everything (films, series, anime, books, music, cloud)"} {print}' \
  "$CONF" > "$CONF.new" && mv "$CONF.new" "$CONF"
systemctl daemon-reload
testparm -s >/dev/null 2>&1 || { echo "smb.conf check failed - restoring"; cp "$CONF.before-homelab-drive" "$CONF"; exit 1; }
systemctl reload smbd
echo "Done: \\\\$(hostname -I | cut -d" " -f1)\\Homelab now shows everything. Reopen O: on the PCs."
