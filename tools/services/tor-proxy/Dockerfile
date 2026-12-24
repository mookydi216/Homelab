# 2026-11-30 (owner: Tor browser as a real phone browser): a plain Tor daemon, no browser. The phone app's Tor
# browser and the server's Tor downloads use its SOCKS port. ~30 MB RAM instead of the 2 GB Tor Browser container.
# 2026-12-06 (owner: "make Tor work for a phone browser"): privoxy on 8118 turns Tor's SOCKS into a normal HTTP proxy,
# so any browser on the phone (Firefox, Chrome, Brave) can use it through Wi-Fi proxy settings or the agent's
# /tor.pac (everything through Tor) and /tor-onion.pac (only .onion sites through Tor).
FROM alpine:3.20
# tor first, so its user id stays the one that owns the existing data volume
RUN apk add --no-cache tor && apk add --no-cache privoxy && mkdir -p /var/lib/tor && chown -R tor /var/lib/tor
COPY torrc /etc/tor/torrc
COPY privoxy.conf /etc/privoxy/tor.conf
RUN chmod 755 /etc/privoxy && chmod 644 /etc/privoxy/tor.conf
COPY start.sh /start.sh
USER tor
CMD ["/bin/sh", "/start.sh"]
