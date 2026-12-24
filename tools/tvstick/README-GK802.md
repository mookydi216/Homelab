# Homelab TV stick — Zealz GK802

Turns the Zealz GK802 HDMI stick into a Homelab TV player: films, series, anime and music from the server play
full screen on the TV, started and controlled from the phone's **TV** page (pause, seek, volume, stop).

## What the stick is, and why Linux

- Freescale/NXP **i.MX6 Quad**, 1 GB RAM, Wi-Fi, HDMI, one internal **microSD** slot it boots from.
- It shipped with Android 4.x. Current Jellyfin / Kodi apps need Android 5 or newer, so its Android can't be used.
- Mainline Linux supports it (`imx6q-gk802.dts`). It decodes **H.264 up to 1080p** in hardware but not HEVC, so the
  server has Jellyfin convert films to H.264 1080p while sending them. The stick never needs to be fast.

## What you get on the card

| Part | What it is |
|---|---|
| Boot loader | U-Boot for i.MX6 dongles (`gk802` target), built from source |
| System | Debian 12 (32-bit ARM), mainline kernel with the GK802 device tree |
| Player | `mpv` straight on the screen (no desktop): GPU output, hardware H.264 decoding |
| Receiver | `homelab_tv.py` — a tiny web API on port 8790 that takes "play / pause / seek / stop" from the server |
| Network | Wi-Fi (the stick has no network socket), the details you type in when making the card |
| Security | A private key, written onto the card **and** into the server, so only your server can control it |

## Steps

1. **Tools, once** (on the server):
   ```bash
   sudo apt install debootstrap qemu-user-static binfmt-support gcc-arm-linux-gnueabihf u-boot-tools \
        parted device-tree-compiler bc bison flex libssl-dev
   ```
2. **Take the microSD card out of the stick.** The slot is under the small cover at the end without the HDMI plug.
   Put it in a USB card reader on the server and find its name with `lsblk` (it is the small card, for
   example `/dev/sdc`, **not** the server's own disks or the BackupPen).
3. **Make the card** (asks for the Wi-Fi name and password and the stick's name, then for `YES`):
   ```bash
   cd ~/projects/kicad-projects/Homelab-github
   sudo bash tools/tvstick/make-gk802-card.sh /dev/sdX
   ```
   It first saves the card as it is now (the stick's Android) to `tools/tvstick/gk802-backup-<date>.img.gz`.
   The first run takes 20–40 minutes (it builds the boot loader and a small Debian); later runs are quicker.
4. **Card back in the stick**, stick in the TV's HDMI, its USB cable to power (a TV USB port often isn't strong
   enough — use a 5 V / 2 A phone charger). After about a minute the TV shows **Homelab TV · ready**.
5. **On the phone:** Server › TV › Devices → **Living room TV** (or the name you gave it) appears. Pick a film and
   choose it as the device. The server finds the stick's address by itself the first time.

## Windows laptop (no Linux card access): make an image here, flash it with balenaEtcher

On the server (once, then ~20-40 min):
```bash
sudo apt install debootstrap qemu-user-static binfmt-support gcc-arm-linux-gnueabihf u-boot-tools \
     parted device-tree-compiler bc bison flex libssl-dev xz-utils
cd ~/projects/kicad-projects/Homelab-github
sudo HOMELAB_TV_KEY="$(python3 -c "import json;print(json.load(open('$HOME/homelab/agent/tvstick.json'))['key'])")" \
     bash tools/tvstick/make-gk802-card.sh --image ~/Public/gk802-homelab-tv.img
```
It asks for the Wi-Fi name and password and the stick's name. On the laptop open `\\192.168.1.150\Public`, copy
`gk802-homelab-tv.img.xz`, and write it to the microSD card with **balenaEtcher** (Flash from file → the card → Flash).
balenaEtcher replaces the whole card - copy anything you want to keep off it first.

## Using it

- Watch › a film › **Share to TV**, or Server › TV › Movie → pick the stick.
- Pause, seek, volume and stop from the TV page. **TV off** stops it and the TV shows *ready* again.
- Music plays the same way (Server › TV › Music).
- Emergency login on the TV: user `tv`, password `homelab` — change it (`passwd tv`) over SSH:
  `ssh tv@gk802-tv.local`.

## If it does not start

- **TV stays black, no "ready":** the boot loader or kernel did not start. A 3.3 V USB-serial adapter on the
  stick's serial pads (console `ttymxc3`, 115200 baud) shows why. Without it, try another microSD card.
- **"ready" shows but the phone can't find it:** the Wi-Fi details were wrong or the stick is on a different
  network. Make the card again (it reuses the build, so it is quick).
- **Picture stutters:** the film is being converted live by Jellyfin on the server; very large 4K files take the
  server a moment. Lower the quality in Jellyfin's playback settings if it keeps happening.

## Getting Android back

```bash
gunzip -c tools/tvstick/gk802-backup-<date>.img.gz | sudo dd of=/dev/sdX bs=4M status=progress
```

## Files

- `make-gk802-card.sh` — makes the card (runs on the server, needs `sudo`)
- `homelab_tv.py` — the receiver that runs on the stick
- Server side: `agent/tv_stick.py` (find, play, control) and the TV page routes `/v1/tv/stick`, `/v1/tv/stick/find`

What has been tested: the receiver and the server side, end to end with a stand-in player. The boot on the stick
itself can only be tested with the stick.
