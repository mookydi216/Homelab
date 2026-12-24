#!/bin/sh
# Tor first, then the HTTP side; if either stops the container stops (restart=unless-stopped brings it back).
privoxy --no-daemon /etc/privoxy/tor.conf & P=$!
tor -f /etc/tor/torrc & T=$!
trap 'kill $T $P 2>/dev/null; wait; exit 143' TERM INT
while kill -0 $T 2>/dev/null && kill -0 $P 2>/dev/null; do sleep 5 & wait $!; done
kill $T $P 2>/dev/null
exit 1
