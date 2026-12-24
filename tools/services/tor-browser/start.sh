#!/bin/sh
# 2026-11-30: one Xvfb screen, one VNC server, one Tor Browser - all inside this container.
# 2026-12-01 (K5): remove stale profile and X locks, keep the browser in the foreground, keep PID 1 alive
# while Firefox runs, and turn `docker stop` into a clean 143 instead of a 137 after the 10 s kill.
set -e
export DISPLAY=:99

mkdir -p /downloads /home/toruser/profile
chown 1000:1000 /downloads /home/toruser/profile 2>/dev/null || true

# Applied on every start: downloads from the browser go to the same server folder the phone's links use.
cat > /home/toruser/profile/user.js <<'EOF'
user_pref("torbrowser.settings.quickstart.enabled", true);
user_pref("extensions.torlauncher.prompt_at_startup", false);
user_pref("browser.download.dir", "/downloads");
user_pref("browser.download.folderList", 2);
user_pref("browser.download.useDownloadDir", true);
user_pref("browser.download.manager.showWhenStarting", false);
user_pref("browser.helperApps.neverAsk.saveToDisk", "application/pdf,application/octet-stream,text/plain,text/html,application/zip");
EOF
chown 1000:1000 /home/toruser/profile/user.js 2>/dev/null || true

# A container stopped while the browser was running leaves Firefox's singleton locks behind. On the next
# start Firefox would think another copy is open and quit at once. Remove them only when no Firefox runs.
if ! pgrep -u toruser -f '[f]irefox' >/dev/null 2>&1; then
    rm -f /home/toruser/profile/parent.lock /home/toruser/profile/lock /home/toruser/profile/.parentlock
fi

# /tmp survives `docker stop`, so the X socket lock from the last run stays behind and Xvfb refuses to
# start ("cannot open display :99"). Clear it only when no Xvfb of ours is running.
if ! pgrep -x Xvfb >/dev/null 2>&1; then
    rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
fi

Xvfb :99 -screen 0 1280x800x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
sleep 1
x11vnc -display :99 -nopw -forever -shared -rfbport 5900 -quiet >/tmp/x11vnc.log 2>&1 &

# `docker stop` sends TERM to PID 1 only. Forward it to the browser's own process group and exit 143
# ourselves, so an on-purpose stop is recorded as 143 (the agent ignores that) and not 137.
child=
on_stop() {
    trap - TERM INT
    if [ -n "$child" ]; then
        kill -TERM -"$child" 2>/dev/null || true
        wait "$child" 2>/dev/null || true
    fi
    exit 143
}
trap on_stop TERM INT

# --verbose keeps the launcher in the foreground. setsid gives the whole browser its own process group
# so the stop trap can signal it without touching Xvfb/x11vnc. If Firefox still detaches, wait for its
# process instead of letting PID 1 exit under it.
setsid su -s /bin/sh toruser -c 'DISPLAY=:99 exec /opt/tor-browser/Browser/start-tor-browser --verbose --profile /home/toruser/profile' &
child=$!
rc=0
wait "$child" || rc=$?
if pgrep -u toruser -f '[f]irefox' >/dev/null 2>&1; then
    while pgrep -u toruser -f '[f]irefox' >/dev/null 2>&1; do sleep 2; done
    rc=0
fi
exit "$rc"
