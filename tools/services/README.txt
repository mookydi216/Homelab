EXTRA SERVICES (optional) - started by:  bash install-everything.sh --services

  adguard/      AdGuard Home - blocks ads for the whole network. Web page: http://<server>:3003, DNS on port 53
  immich/       Immich - photo library with face recognition and smart search. http://<server>:2283
  paperless/    Paperless-ngx - documents with text search (OCR). http://<server>:8000
  qbittorrent/  qBittorrent - torrent downloads. http://<server>:8085
  jellyfin/     Jellyfin - films, music and audiobooks for the TV/phone apps (Intel Quick Sync). http://<server>:8096
  homeassistant/ Home Assistant - smart home hub, local voice (language from install.conf). http://<server>:8123
                (ha-setup.py does the first-start set-up and the voice assistant)
  esphome/      ESPHome dashboard - firmware for ESP32 boards (voice satellite). http://<server>:6052
  wyoming/      Local voice pieces for Home Assistant: whisper (10300), piper (10200), openwakeword (10400)
  forgejo/      Forgejo - private git server + CI runner. http://<server>:3005, git over ssh on port 2222

They are installed into ~/services/<name>/ and run with Docker (they restart by themselves at boot).
No passwords are stored in this folder: the installer makes new ones on the machine and writes them to
  ~/services/credentials.txt     (logins, for you)
  ~/services/integrations.env    (the same, for the Homelab program)
Run the installer again at any time: it keeps existing settings and passwords.
