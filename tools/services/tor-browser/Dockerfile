# 2026-11-30 (owner): a small, separate container for Tor Browser in the Screens page.
# No media library, no qBittorrent, no host Tor install. The browser's downloads and profile are bind mounts
# owned by the agent; stopping the container never deletes either one.
FROM debian:stable-slim

ARG TB_VERSION=16.0.4
ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg gpgv xz-utils procps xvfb x11vnc \
        libgtk-3-0 libdbus-1-3 libx11-xcb1 libasound2 libxtst6 libxss1 libnss3 \
        libgbm1 libxkbcommon0 libatk-bridge2.0-0 libatk1.0-0 libcups2 libdrm2 \
        libpango-1.0-0 libcairo2 fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

# Official Tor Project tarball, checked against the signed checksum list before it is unpacked.
WORKDIR /tmp
RUN curl -fsSLO "https://dist.torproject.org/torbrowser/${TB_VERSION}/tor-browser-linux-x86_64-${TB_VERSION}.tar.xz" \
    && curl -fsSLO "https://dist.torproject.org/torbrowser/${TB_VERSION}/sha256sums-signed-build.txt" \
    && curl -fsSLO "https://dist.torproject.org/torbrowser/${TB_VERSION}/sha256sums-signed-build.txt.asc" \
    && curl -fsSL "https://keys.openpgp.org/vks/v1/by-fingerprint/EF6E286DDA85EA2A4BA7DE684E2C6E8793298290" \
       | gpg --dearmor > /usr/share/keyrings/tor-browser.gpg \
    && gpgv --keyring /usr/share/keyrings/tor-browser.gpg sha256sums-signed-build.txt.asc sha256sums-signed-build.txt \
    && grep " tor-browser-linux-x86_64-${TB_VERSION}.tar.xz$" sha256sums-signed-build.txt | sha256sum -c - \
    && tar -xf "tor-browser-linux-x86_64-${TB_VERSION}.tar.xz" -C /opt \
    && mv /opt/tor-browser "/opt/tor-browser-${TB_VERSION}" \
    && ln -s "/opt/tor-browser-${TB_VERSION}" /opt/tor-browser \
    && rm -f /tmp/tor-browser-linux-x86_64-*.tar.xz /tmp/sha256sums*

# 2026-12-23: no SocksPort of our own. The browser already opens 9150 for itself (a second one clashes), and the
# server's Tor downloads use the separate homelab-tor-proxy container.
RUN useradd -u 1000 -m -s /bin/sh toruser \
    && mkdir -p /downloads /home/toruser/profile \
    && chown -R 1000:1000 /downloads /home/toruser /opt/tor-browser-${TB_VERSION}

COPY start.sh /usr/local/bin/start-tor-container.sh
RUN chmod +x /usr/local/bin/start-tor-container.sh

EXPOSE 5900 9150
ENTRYPOINT ["/usr/local/bin/start-tor-container.sh"]
