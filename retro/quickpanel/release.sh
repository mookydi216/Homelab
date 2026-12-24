#!/bin/sh
# release.sh <folder with qp and lib/ built for the consoles> <folder>   the files of a GitHub release
set -e; cd "$(dirname "$0")"; mkdir -p "$2"; O="$(cd "$2" && pwd)"; B="$(cd "$1" && pwd)"
rm -rf "$O/quickpanel" "$O"/quickpanel*; sh ./pack.sh "$B" "$O/quickpanel" -
(cd "$O" && python3 -m zipfile -c quickpanel-dArkOS.zip quickpanel); cp "$O/quickpanel/VERSION" "$O/quickpanel.version"
cp "Install Quick Panel.sh" "$O/install-quick-panel.sh"; rm -rf "$O/quickpanel"; ls -l "$O"
