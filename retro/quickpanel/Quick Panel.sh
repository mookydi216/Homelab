#!/bin/bash
# Opens the quick panel without its buttons, for when they were set to something that does not work.
# In the panel: Quick Settings, Open buttons, "Back to Select + X".
systemctl is-active --quiet quickpanel || { sudo systemctl reset-failed quickpanel 2>/dev/null; sudo systemctl start quickpanel; sleep 2; }
printf "\033c" > /dev/tty1 2>/dev/null
sudo systemctl kill -s USR1 --kill-who=main quickpanel || { echo "The quick panel is not installed." > /dev/tty1; sleep 4; exit 1; }
for i in {1..40}; do [ -e /dev/shm/quickpanel.open ] && break; sleep 0.1; done
while [ -e /dev/shm/quickpanel.open ] && systemctl is-active --quiet quickpanel; do sleep 0.2; done
printf "\033c" > /dev/tty1 2>/dev/null
