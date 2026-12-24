#!/bin/bash
# SafeBox: ~/SafeBox lives on the NVMe SSD; every change is copied within seconds to ~/.SafeBox-copy on the
# 2 TB hard drive, so the files survive either drive dying. Deleted/overwritten files are kept for 30 days in
# ~/.SafeBox-copy/.deleted/<date>/ (so a mistake or ransomware-style wipe can be undone).
SRC="$HOME/SafeBox/"; DST="$HOME/.SafeBox-copy/"
sync_now() {
  mountpoint -q "$HOME/SafeBox" || { echo "SafeBox SSD not mounted - not syncing"; return; }
  local rc
  ionice -c3 nice -n 19 rsync -aHAX --delete --backup --backup-dir="$DST/.deleted/$(date +%F)" \
    --exclude=/.deleted/ --exclude=/lost+found/ "$SRC" "$DST"
  rc=$?
  # 24 = a file went away while copying, which is normal; anything else: no "last sync" time, no old copies removed
  [ $rc = 0 ] || [ $rc = 24 ] || { echo "SafeBox copy failed (rsync $rc)"; return 1; }
  find "$DST/.deleted" -mindepth 1 -maxdepth 1 -type d -mtime +30 -exec rm -rf {} + 2>/dev/null
  date +%s > "$HOME/.cache/safebox-last-sync"
}
sync_now
while true; do
  inotifywait -qq -r -e close_write,move,delete,create,attrib --exclude '/lost\+found' "$SRC" -t 900
  [ $? = 1 ] && sleep 60          # 1 = it could not watch (box not there, too many folders): don't spin
  # let a burst of changes settle: wait until nothing changed for 30 s (a big copy into the box = one sync at the end,
  # plus at most one every 10 minutes while it runs)
  start=$(date +%s)
  while inotifywait -qq -r -e close_write,move,delete,create --exclude '/lost\+found' "$SRC" -t 30; do
    [ $(( $(date +%s) - start )) -gt 600 ] && break
  done
  sync_now
done
