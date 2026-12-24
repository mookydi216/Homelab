#!/bin/sh
# Installs the quick panel on a dArkOS / ArkOS handheld:  sudo sh install.sh     (sudo sh install.sh remove  takes it away)
[ "$(id -u)" = 0 ] || exec sudo sh "$0" "$@"
H="$(cd "$(dirname "$0")" && pwd)"
# Started from the console's menu (or an app in it)? The menu restarts below and would take this script with it.
if grep -q 'emulationstation' /proc/self/cgroup 2>/dev/null; then
  cp -r "$H" /tmp/quickpanel-install.$$ && systemd-run --quiet --collect --unit=quickpanel-install /bin/sh -c 'sh "$0/install.sh" "$@"; rm -rf "$0"' "/tmp/quickpanel-install.$$" "$@" && { echo "The menu restarts in a moment, then it is done."; exit 0; }
fi
# On its first page the console's menu starts its screensaver as soon as Select goes down, which hid everything behind the panel.
# The menu has its own switch for that (UI settings, "Screensaver controls"). It writes its settings when it ends, so it is stopped first.
menu_select() {
  f=/home/ark/.emulationstation/es_settings.cfg; [ -f "$f" ] || return 0
  grep -q 'name="ScreenSaverControls" value="false"' "$f" && now=false || now=true
  [ "$now" = "$1" ] && return 0
  on=$(systemctl is-active emulationstation); [ "$on" = active ] && systemctl stop emulationstation
  t=$(mktemp "$f.XXXXXX") && grep -v 'name="ScreenSaverControls"' "$f" > "$t"
  if [ "$1" = false ]; then line='<bool name="ScreenSaverControls" value="false" />'; if grep -q '^</' "$t"; then sed -i "\$i $line" "$t"; else echo "$line" >> "$t"; fi; fi
  if [ -s "$t" ]; then chown --reference="$f" "$t"; chmod --reference="$f" "$t"; mv "$t" "$f"; else rm -f "$t"; fi
  [ "$on" = active ] && systemctl start emulationstation; return 0
}
if [ "$1" = remove ]; then [ ! -f /etc/quickpanel-speeds ] || python3 /home/ark/quickpanel/speeds.py remove; menu_select true; sh /home/ark/quickpanel/hotkeys.sh back; sh /home/ark/quickpanel/lock.sh off; systemctl disable --now quickpanel.service quickpanel-update.timer 2>/dev/null; rm -f /etc/systemd/system/quickpanel.service /etc/systemd/system/quickpanel-update.*; systemctl daemon-reload; rm -rf /home/ark/quickpanel /home/ark/quickpanel.old "/opt/system/Tools/Quick Panel.sh" "/opt/system/Quick Panel.sh"; echo "removed (your panel settings stay in ~/.config/quickpanel)"; exit 0; fi
[ "$(uname -m)" = aarch64 ] || { echo "this console is not 64 bit"; exit 1; }
systemctl stop quickpanel.service 2>/dev/null
sh "$H/update.sh" "$H"; [ -x /home/ark/quickpanel/qp ] || { echo "the files could not be copied"; exit 1; }
/home/ark/quickpanel/qp hw || { echo "this console was not understood"; exit 1; }
cp /home/ark/quickpanel/quickpanel.service /etc/systemd/system/
cat > /etc/systemd/system/quickpanel-update.service <<X
[Service]
Type=oneshot
ExecStart=/bin/sh -c 'sh /home/ark/quickpanel/update.sh; [ \$? = 10 ] && cp /home/ark/quickpanel/quickpanel.service /etc/systemd/system/ && systemctl daemon-reload && systemctl restart quickpanel.service; true'
X
cat > /etc/systemd/system/quickpanel-update.timer <<X
[Timer]
OnBootSec=5min
OnUnitActiveSec=30min
[Install]
WantedBy=timers.target
X
menu_select false; sh /home/ark/quickpanel/hotkeys.sh fit; sh /home/ark/quickpanel/lock.sh on
T="/opt/system/Tools"; [ -d "$T" ] || T="/opt/system"; cp "$H/Quick Panel.sh" "$T/Quick Panel.sh" && chmod 755 "$T/Quick Panel.sh"
systemctl daemon-reload; systemctl enable --now quickpanel.service quickpanel-update.timer; sleep 2; systemctl --no-pager --lines=3 status quickpanel.service | tail -4
