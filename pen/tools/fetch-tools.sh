#!/usr/bin/env bash
# Download portable Moonlight + RustDesk (Linux AppImages) into this folder, so the pen can
# launch them with nothing installed on the borrowed PC. Run once, on the pen, with internet:
#   ./fetch-tools.sh
# These binaries are big and update often, so they are fetched rather than shipped in git.
set -euo pipefail
cd "$(dirname "$0")"

latest() { # repo, grep-pattern
  curl -fsSL "https://api.github.com/repos/$1/releases/latest" \
    | grep -oE '"browser_download_url": *"[^"]+"' | cut -d'"' -f4 | grep -E "$2" | head -1
}

echo "Fetching portable tools into $(pwd) ..."

if url=$(latest "moonlight-stream/moonlight-qt" 'Moonlight.*\.AppImage$'); [ -n "${url:-}" ]; then
  curl -fL "$url" -o moonlight && chmod +x moonlight && echo "  moonlight ready"
else
  echo "  (no Moonlight AppImage found — install moonlight-qt from your package manager instead)"
fi

if url=$(latest "rustdesk/rustdesk" 'rustdesk-.*-x86_64\.AppImage$'); [ -n "${url:-}" ]; then
  curl -fL "$url" -o rustdesk && chmod +x rustdesk && echo "  rustdesk ready"
else
  echo "  (no RustDesk AppImage found)"
fi

echo "Done. The pen's Remote desktop / RustDesk options will now use these."
