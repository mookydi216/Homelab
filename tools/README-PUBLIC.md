# Homelab - install pack

Turns an Ubuntu / Debian machine (a small PC with 8-16 GB RAM is enough) into a home server: the
Homelab agent (phone / watch / web control, library, notes, documents, files, backups) plus optional
self-hosted services.

## Install

```bash
git clone <this repository> homelab-install     # or copy the folder from a USB drive
bash homelab-install/install-everything.sh
```

- Run it as your normal user; it asks for your sudo password once.
- First run: a few questions (login name, time zone, voice language, ...) saved to
  `~/.config/homelab/install.conf`. To answer them in advance, copy `install.conf.example` to
  `install.conf` next to the script and edit it.
- A menu lets you pick the optional parts. Everything is safe to run again; existing settings and
  passwords are kept.
- `--help` shows all options, `--manual` lists what you must download or do yourself.

## Optional parts

| Part | What |
|---|---|
| network / ethernet-only | Wake-on-LAN in netplan; Wi-Fi off (cable only) |
| desktop | virtual screen (Xvfb + Xfce + x11vnc on 127.0.0.1:5900) for the apps' "PC screen" |
| penmount | mounts your backup USB drive (by label) every 15 minutes |
| ollama | local AI (Ollama, default model moondream) as a user service with a memory cap |
| claude | Claude Code Remote Control as a user service (you log in yourself) |
| clamav, tailscale, kicad, devtools | virus scanner, VPN, KiCad 10, developer tools |
| adguard | AdGuard Home - network ad blocker (web :3003, DNS :53) |
| immich | photos with faces and smart search (:2283) |
| paperless | documents with OCR (:8000) |
| qbittorrent | torrents with movies/music/books categories (:8085) |
| jellyfin | films, music, audiobooks for TV / phone apps (:8096) |
| homeassistant | smart home + ESPHome + local voice (Wyoming whisper / piper / openWakeWord) (:8123) |
| forgejo | private git server + CI runner (:3005, ssh :2222) |
| mqtt | Mosquitto MQTT broker (:1883) for Home Assistant, ring-mqtt and the agent |
| ring | Ring doorbell / cameras through ring-mqtt (one-time Ring login on :55123; RTSP :8554) |
| arr | Prowlarr (:9696) + Radarr (:7878), linked to qBittorrent; all public magnet-site indexers are added automatically |

Passwords for the services are generated on your machine and written to `~/services/credentials.txt`
(mode 600). Nothing secret is stored in this pack.

## After the install

See `docs/OWNER-TODO-GUIDE.md` for the steps only you can do (BIOS, router DNS / fixed address,
Cloudflare tunnel, Tailscale login, TV apps, Google Home, ...).

The phone / watch apps are not in this pack: build them from the source repository or take them from
a release, and put the `.apk` files in `apks/` before installing (or later, then run the installer again).
