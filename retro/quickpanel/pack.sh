#!/bin/sh
# puts everything a console needs into one folder:
#   pack.sh <folder with qp and lib/ built for the consoles> <folder> [folder with the Homelab Retro app, or -] [folder with Homelab Home, from its pack.sh]
set -e; cd "$(dirname "$0")"; A="${3:-..}"; rm -rf "$2"; mkdir -p "$2"; cp "$1/qp" "$2/qp"; cp -r "$1/lib" "$2/lib"
cp -r "Quick Panel.sh" fonts plugins store quickpanel.service update.sh install.sh install-app.sh home.sh hotkeys.sh lock.sh app.sh options.sh PLUGINS.md README.md LICENSE REPO github.py speeds.py "$2/"
date -u +%Y%m%d%H%M > "$2/VERSION"; [ -z "$4" ] || cp -r "$4" "$2/home"
if [ "$A" != - ]; then
  mkdir -p "$2/homelab-retro/ports"; for f in retro-gui.py retro-sync-client.py retro-tui.py retro-sync.sh homelab-retro.gptk install.sh; do cp "$A/$f" "$2/homelab-retro/"; done
  cp "../ports/Homelab Retro.sh" "$2/homelab-retro/ports/"
fi
find "$2" -name __pycache__ -prune -exec rm -rf {} +; cd "$2"; find . -type f ! -name SHA256SUMS | sed 's|^\./||' | sort | tr '\n' '\0' | xargs -0 sha256sum > SHA256SUMS; du -sh . | cut -f1; wc -l < SHA256SUMS
