#!/bin/sh
# Takes over newer versions of the panel and of Homelab Home: from the Homelab sync (pushed/quickpanel) or from GitHub (github.py).
# Runs before the service starts (then without GitHub, a slow network must not hold up the panel) and every half hour. A half finished
# download is never used: every file has to match SHA256SUMS first.   update.sh [folder]   takes that folder, whatever its version.
D="${QP_HOME:-/home/ark/quickpanel}"; HOMEAPP="${QP_HOMEAPP:-/home/ark/homelab-home}"; NOW=/dev/shm/quickpanel.look; code=0
version() { v=$(cat "$1/VERSION" 2>/dev/null); echo "${v:-0}"; }
github() { if [ -z "$QP_OFFLINE" ]; then python3 "$D/github.py" "$1" $look; fi; }
look=""; [ -e "$NOW" ] && look=now

take() {   # take FOLDER: it becomes the panel
  S="$1"; N="$D.new"
  (cd "$S" && sha256sum -c --quiet SHA256SUMS >/dev/null 2>&1) || { echo "quickpanel: the new files are not complete yet"; return 1; }
  rm -rf "$N"; mkdir -p "$N" || return 1
  (cd "$S" && while read -r _ f; do f="${f#\*}"; mkdir -p "$N/$(dirname "$f")"; cp "$f" "$N/$f" || exit 1; done < SHA256SUMS) || { rm -rf "$N"; return 1; }
  cp "$S/SHA256SUMS" "$N/"; chmod 755 "$N/qp" "$N/update.sh" "$N"/plugins/*/run "$N"/store/*/run
  # store items, your own plugins and Homelab Home stay
  if [ -d "$D/plugins" ]; then for p in "$D"/plugins/*; do n=$(basename "$p"); if [ -d "$N/store/$n" ]; then cp -r "$N/store/$n" "$N/plugins/"; elif [ ! -d "$N/plugins/$n" ] && ! grep -q " plugins/$n/run" "$D/SHA256SUMS" 2>/dev/null; then cp -r "$p" "$N/plugins/"; fi; done; fi
  if [ -d "$D/home" ] && [ "$(version "$D/home")" -gt "$(version "$N/home")" ]; then rm -rf "$N/home"; cp -r "$D/home" "$N/home"; fi
  chmod 755 "$N/home/emulationstation" "$N/home/bin/emulationstation" 2>/dev/null
  chown -R ark:ark "$N" 2>/dev/null; rm -rf "$D.old"; [ -d "$D" ] && mv "$D" "$D.old"; mv "$N" "$D"; echo "quickpanel: updated"; code=10
}

if [ -n "$1" ]; then
  cmp -s "$1/SHA256SUMS" "$D/SHA256SUMS" || take "$1"
else
  for S in /roms/homelab-retro/pushed/quickpanel /roms2/homelab-retro/pushed/quickpanel "$(github fetch)"; do
    [ -f "$S/SHA256SUMS" ] || continue
    cmp -s "$S/SHA256SUMS" "$D/SHA256SUMS" && continue
    [ "$(version "$S")" -ge "$(version "$D")" ] && take "$S"   # never back to an older one
  done
fi

# Homelab Home, when it is this console's menu: the new one is there the next time the menu starts
if [ -f "$HOMEAPP/VERSION" ]; then
  if [ -z "$1" ]; then
    S=$(github home); [ -f "$S/VERSION" ] && { rm -rf "$D/home"; cp -r "$S" "$D/home"; rm -rf "$D/home/quickpanel"; chown -R ark:ark "$D/home" 2>/dev/null; }
  fi
  [ ! -f "$D/home/install.sh" ] || [ "$(version "$D/home")" -le "$(version "$HOMEAPP")" ] || sh "$D/home/install.sh" update
fi
rm -f "$NOW"
exit $code
