#!/usr/bin/env bash
# Make the Zealz GK802 TV stick's microSD card: Debian 12 (armhf) + GK802 boot loader + the Homelab TV receiver.
#
#   sudo bash tools/tvstick/make-gk802-card.sh /dev/sdX            # the stick's microSD card in a USB reader
#
# What it does (asks before anything is written to the card):
#   1. backs the card up first (gk802-backup-<date>.img.gz in this folder) - that is the stick's Android
#   2. builds the GK802 boot loader (U-Boot for i.MX6 HDMI dongles) with the ARM cross compiler
#   3. builds a small Debian 12 for 32-bit ARM with the mainline kernel (it has the GK802 device tree),
#      mpv, Wi-Fi (the stick has no network socket) and the Homelab TV receiver
#   4. writes the boot loader at 1 KiB, a FAT boot partition and an ext4 system partition
#   5. writes the Wi-Fi details, this server's address and a private key onto the card, and tells the server
#      about the stick (tvstick.json next to the agent's config) - no pairing step afterwards
#
# Put the old Android back:   gunzip -c gk802-backup-<date>.img.gz | sudo dd of=/dev/sdX bs=4M status=progress
#
# Tested pieces: the receiver and the server side. The boot itself can only be tested with the stick: if the TV
# stays black, see README-GK802.md "If it does not start" (a 3.3 V USB-serial adapter shows the boot messages).
set -euo pipefail

# Or make an image file to flash from another computer (Windows: balenaEtcher):
#   sudo bash tools/tvstick/make-gk802-card.sh --image ~/Public/gk802-homelab-tv.img
IMAGE=""
if [ "${1:-}" = "--image" ]; then IMAGE="${2:-}"; [ -n "$IMAGE" ] || { echo "give the image file name" >&2; exit 1; }; fi
DEV="${1:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"
AGENT_DIR="${HOMELAB_AGENT_DIR:-/home/${SUDO_USER:-$USER}/homelab/agent}"
WORK="${WORK:-/var/tmp/gk802-build}"
SUITE=bookworm
MIRROR=http://deb.debian.org/debian
UBOOT_GIT=https://github.com/steeve/uboot-imx6dongle.git

die() { echo "ERROR: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run with sudo"
if [ -n "$IMAGE" ]; then
  DEV=""   # set to a loop device after the questions (no card, no backup)
else
[ -b "$DEV" ] || die "give the microSD card's device, e.g. /dev/sdb (see: lsblk)"
ROOTDEV=$(findmnt -n -o SOURCE / | sed 's/[0-9]*$//;s/p$//')
[ "$DEV" != "$ROOTDEV" ] || die "$DEV holds this server's own system - not that one"
lsblk -no MOUNTPOINT "$DEV" | grep -q . && die "$DEV is mounted - unmount it first (it must not be one of this server's disks)"
SIZE=$(( $(blockdev --getsize64 "$DEV") / 1024 / 1024 / 1024 ))
[ "$SIZE" -le 64 ] || die "$DEV is ${SIZE} GB - that is not the stick's microSD card"
fi

need=()
for t in debootstrap qemu-arm-static arm-linux-gnueabihf-gcc mkimage mkfs.ext2 parted dtc bc; do command -v $t >/dev/null || need+=($t); done
if [ ${#need[@]} -gt 0 ]; then
  echo "Missing tools: ${need[*]}"
  echo "Install them once with:"
  echo "  sudo apt install debootstrap qemu-user-static binfmt-support gcc-arm-linux-gnueabihf u-boot-tools dosfstools parted device-tree-compiler bc bison flex libssl-dev"
  exit 1
fi

[ -n "$DEV" ] && lsblk "$DEV"
# Everything can come from the environment (so another computer can make the card): GK802_SSID, GK802_PSK,
# GK802_NAME, HOMELAB_TV_KEY (the key the server already has), HOMELAB_SERVER_IP, GK802_CONFIRM=YES.
SSID="${GK802_SSID:-}"; PSK="${GK802_PSK:-}"; NAME="${GK802_NAME:-}"
[ -n "$SSID" ] || read -r -p "Wi-Fi name (SSID) the stick should join: " SSID
[ -n "$PSK" ] || { read -r -s -p "Wi-Fi password: " PSK; echo; }
[ -n "$NAME" ] || { read -r -p "Name for the stick [Living room TV]: " NAME; NAME=${NAME:-Living room TV}; }
SERVER_IP="${HOMELAB_SERVER_IP:-$(ip -4 route get 1.1.1.1 | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')}"
KEY="${HOMELAB_TV_KEY:-$(head -c 24 /dev/urandom | base64 | tr -d '/+=' | head -c 32)}"
echo
if [ -n "$IMAGE" ]; then echo "An image file will be made: $IMAGE(.xz)"; else echo "Everything on $DEV will be replaced (after a backup)."; fi
OK="${GK802_CONFIRM:-}"
[ "$OK" = "YES" ] || { echo "Type YES to go on."; read -r OK; }
[ "$OK" = "YES" ] || die "stopped - nothing was written"

mkdir -p "$WORK"; cd "$WORK"

if [ -z "$IMAGE" ]; then
echo "== 1/5 backing up the card (the stick's Android) =="
BK="$HERE/gk802-backup-$(date +%Y%m%d-%H%M).img.gz"
dd if="$DEV" bs=4M status=progress | gzip -1 > "$BK"
chown "${SUDO_USER:-root}" "$BK" || true
echo "backup: $BK"
else
echo "== 1/5 image file instead of a card: no backup here (balenaEtcher overwrites the card; save it first if you want Android back) =="
fi

echo "== 2/5 boot loader =="
if [ ! -f u-boot/u-boot.imx ]; then
  rm -rf u-boot; git clone --depth 1 "$UBOOT_GIT" u-boot
  # 2013 code: newer compilers need -fcommon and a few relaxed warnings
  make -C u-boot CROSS_COMPILE=arm-linux-gnueabihf- KCFLAGS="-fcommon -w" HOSTCFLAGS="-fcommon" gk802_config
  make -C u-boot -j"$(nproc)" CROSS_COMPILE=arm-linux-gnueabihf- KCFLAGS="-fcommon -w" HOSTCFLAGS="-fcommon" u-boot.imx
fi
[ -f u-boot/u-boot.imx ] || die "the boot loader did not build - see $WORK/u-boot"

echo "== 3/5 Debian $SUITE armhf (takes a while) =="
ROOT="$WORK/rootfs"
if [ ! -f "$ROOT/.done" ]; then
  rm -rf "$ROOT"
  debootstrap --arch=armhf --foreign --components=main,non-free-firmware \
    --include=linux-image-armmp,systemd-sysv,wpasupplicant,iw,firmware-realtek,firmware-misc-nonfree,mpv,python3,alsa-utils,openssh-server,ca-certificates,avahi-daemon,cec-utils,initramfs-tools \
    "$SUITE" "$ROOT" "$MIRROR"
  cp "$(command -v qemu-arm-static)" "$ROOT/usr/bin/"
  chroot "$ROOT" /debootstrap/debootstrap --second-stage
  touch "$ROOT/.done"
fi

echo "== 4/5 the stick's settings and the Homelab receiver =="
echo "gk802-tv" > "$ROOT/etc/hostname"
install -m 0755 "$HERE/homelab_tv.py" "$ROOT/usr/local/bin/homelab_tv.py"
python3 - "$ROOT/etc/homelab-tv.json" "$KEY" "$NAME" "$SERVER_IP" <<'PY'
import json, sys
json.dump({"key": sys.argv[2], "name": sys.argv[3], "server": sys.argv[4], "port": 8790}, open(sys.argv[1], "w"), indent=1)
PY
chmod 600 "$ROOT/etc/homelab-tv.json"
cat > "$ROOT/etc/systemd/system/homelab-tv.service" <<'UNIT'
[Unit]
Description=Homelab TV receiver
After=network-online.target sound.target
Wants=network-online.target
[Service]
ExecStart=/usr/bin/python3 /usr/local/bin/homelab_tv.py
Restart=always
RestartSec=3
SupplementaryGroups=video audio render input
[Install]
WantedBy=multi-user.target
UNIT
# Wi-Fi: wpa_supplicant + systemd-networkd (DHCP)
mkdir -p "$ROOT/etc/wpa_supplicant" "$ROOT/etc/systemd/network"
wpa_passphrase "$SSID" "$PSK" | grep -v '#psk' > "$ROOT/etc/wpa_supplicant/wpa_supplicant-wlan0.conf"
chmod 600 "$ROOT/etc/wpa_supplicant/wpa_supplicant-wlan0.conf"
printf '[Match]\nName=wlan0\n[Network]\nDHCP=yes\n' > "$ROOT/etc/systemd/network/25-wlan.network"
cat > "$ROOT/etc/fstab" <<'FST'
LABEL=gkroot  /  ext4  noatime,errors=remount-ro  0 1
FST
# A console login on the TV for emergencies (user tv, password homelab - change it with: passwd tv)
chroot "$ROOT" /bin/sh -c 'id tv >/dev/null 2>&1 || useradd -m -G video,audio,render,input -s /bin/bash tv; echo tv:homelab | chpasswd'
chroot "$ROOT" systemctl enable homelab-tv.service wpa_supplicant@wlan0.service systemd-networkd.service ssh.service avahi-daemon.service
rm -f "$ROOT/usr/bin/qemu-arm-static"

KVER=$(ls "$ROOT/lib/modules" | sort -V | tail -1)
DTB="$ROOT/usr/lib/linux-image-$KVER/imx6q-gk802.dtb"
[ -f "$DTB" ] || DTB=$(find "$ROOT/usr/lib/linux-image-$KVER" -name 'imx6q-gk802.dtb' | head -1)
[ -f "$DTB" ] || die "the Debian kernel has no imx6q-gk802.dtb"

echo "== 5/5 writing the card =="
if [ -n "$IMAGE" ]; then
  rm -f "$IMAGE" "$IMAGE.xz"
  truncate -s 3G "$IMAGE"                       # fits a 4 GB or larger card; the stick only uses what it needs
  DEV=$(losetup -fP --show "$IMAGE")
  trap 'losetup -d "$DEV" 2>/dev/null || true' EXIT
fi
# The GK802 boot loader (include/configs/gk802.h) tries SD slot 1 then 0 and, on the FIRST partition, which must be
# ext2, loads /boot/ubootcmd (a script) - so: partition 1 = small ext2 with /boot/{ubootcmd,uImage,uInitrd,dtb},
# partition 2 = the ext4 system. Its own load address 0x10800000 holds the script, so the files go elsewhere.
umount "${DEV}"* 2>/dev/null || true
wipefs -a "$DEV"
parted -s "$DEV" mklabel msdos mkpart primary ext2 4MiB 260MiB mkpart primary ext4 260MiB 100%
partprobe "$DEV"; sleep 2
P1="${DEV}1"; P2="${DEV}2"; [ -b "$P1" ] || { P1="${DEV}p1"; P2="${DEV}p2"; }
mkfs.ext2 -F -I 128 -L gkboot "$P1"     # 128-byte inodes: what a 2013 boot loader reads safely
mkfs.ext4 -F -L gkroot "$P2"
dd if=u-boot/u-boot.imx of="$DEV" bs=1K seek=1 conv=fsync
M="$WORK/mnt"; mkdir -p "$M"
mount "$P2" "$M"; cp -a "$ROOT"/. "$M"/; sync; umount "$M"
mount "$P1" "$M"; mkdir -p "$M/boot"; B="$M/boot"
mkimage -A arm -O linux -T kernel -C none -a 0x10008000 -e 0x10008000 -n "debian $KVER" -d "$ROOT/boot/vmlinuz-$KVER" "$B/uImage-debian"
mkimage -A arm -O linux -T ramdisk -C gzip -n initrd -d "$ROOT/boot/initrd.img-$KVER" "$B/uInitrd"
cp "$DTB" "$B/imx6q-gk802.dtb"
cat > "$WORK/ubootcmd.txt" <<'BOOT'
setenv bootargs console=ttymxc3,115200 root=LABEL=gkroot rootwait rw consoleblank=0 cma=256M
ext2load mmc ${mmcdev} 0x12000000 /boot/uImage-debian
ext2load mmc ${mmcdev} 0x14000000 /boot/uInitrd
ext2load mmc ${mmcdev} 0x13f00000 /boot/imx6q-gk802.dtb
bootm 0x12000000 0x14000000 0x13f00000
BOOT
mkimage -A arm -O linux -T script -C none -n "homelab tv" -d "$WORK/ubootcmd.txt" "$B/ubootcmd"
sync; umount "$M"
if [ -n "$IMAGE" ]; then
  losetup -d "$DEV"; trap - EXIT
  echo "compressing the image (balenaEtcher reads .img.xz directly)..."
  xz -T0 -6 -f "$IMAGE"
  chown "${SUDO_USER:-root}" "$IMAGE.xz" || true
  echo "image: $IMAGE.xz"
fi

# Tell the Homelab server about the stick (the TV page finds its address by itself) - only when this IS the server;
# on another computer the key came from the server already (HOMELAB_TV_KEY).
if [ -d "$AGENT_DIR" ] && [ -z "${HOMELAB_TV_KEY:-}" ]; then
python3 - "$AGENT_DIR/tvstick.json" "$KEY" "$NAME" <<'PY'
import json, sys
json.dump({"key": sys.argv[2], "name": sys.argv[3], "url": ""}, open(sys.argv[1], "w"), indent=1)
PY
chown "${SUDO_USER:-root}" "$AGENT_DIR/tvstick.json"; chmod 600 "$AGENT_DIR/tvstick.json"
fi

echo
[ -n "$IMAGE" ] && echo "Done. Write $IMAGE.xz to the stick's microSD card with balenaEtcher (Windows: \\\\192.168.1.150\\Public)."
echo "Done. Put the card back in the stick, plug the stick into the TV (and its USB power), wait about 1 minute."
echo "The TV shows 'Homelab TV · ready'. Then in the app: Server > TV > Find the TV stick."
