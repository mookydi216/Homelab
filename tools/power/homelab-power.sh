#!/bin/sh
# 2026-12-06 (P7, owner: "record wattage and power usage over the day"). The CPU package energy counter
# (/sys/class/powercap/intel-rapl:0/energy_uj) is root-only on purpose (it leaks timing to other users), so this
# tiny root service turns it into WATTS every 10 s and writes only that number to /run/homelab-power.json (readable).
# The agent stores it per minute (metrics_store "watts"). Install: sudo install -m 755 homelab-power.sh /usr/local/sbin/
# && sudo cp homelab-power.service /etc/systemd/system/ && sudo systemctl enable --now homelab-power
F=/sys/class/powercap/intel-rapl:0/energy_uj
MAX=$(cat /sys/class/powercap/intel-rapl:0/max_energy_range_uj 2>/dev/null || echo 0)
prev=$(cat "$F"); pt=$(date +%s%N)
while sleep 10; do
  now=$(cat "$F"); nt=$(date +%s%N)
  d=$((now - prev)); [ "$d" -lt 0 ] && d=$((d + MAX))
  dt=$(( (nt - pt) / 1000 ))   # microseconds
  [ "$dt" -gt 0 ] && w=$(awk -v d="$d" -v t="$dt" 'BEGIN{printf "%.2f", d/t}') || w=0
  printf '{"cpu_w": %s, "t": %s}\n' "$w" "$(date +%s)" > /run/homelab-power.json.tmp && mv /run/homelab-power.json.tmp /run/homelab-power.json
  chmod 644 /run/homelab-power.json
  prev=$now; pt=$nt
done
