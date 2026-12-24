# Owner to-do guide - the things only you can do

Everything else is installed and running. These steps need your hands, your passwords or your
accounts, so no script can do them for you. Do them in any order; each one is independent.

In the steps below:

- **SERVER-IP** = the server's address on your home network
- **SERVER** = the server's name
- **DOMAIN** = your own internet domain (only if you use a Cloudflare tunnel)
- **ME** = your login name for the services
- Passwords for the services are in the file `~/services/credentials.txt` on the server. To read it:
  open a terminal on the server (or `ssh` to it) and type `cat ~/services/credentials.txt`.


---

## 3. BIOS / UEFI settings (once, with a keyboard and screen on the server)

1. Plug a screen and keyboard into the server. Restart it (`sudo reboot`).
2. While it starts, keep tapping **Del** or **F2** (some machines: F10 / F12 / Esc) to open the BIOS.
3. Find and set these (names differ a bit between makers; look under *Power*, *Advanced* or *Chipset*):
   1. **Wake on LAN** / **Power On By PCI-E** / **Resume by LAN**: **Enabled**.
      (Lets the phone/watch switch the server on over the network.)
   2. **ErP** / **EuP** / **Deep Sleep**: **Disabled**. (If it is on, the network card has no power
      when the server is off, so Wake-on-LAN cannot work.)
   3. **Restore on AC Power Loss** / **AC Recovery** / **After Power Failure**: **Power On**.
      (The server switches itself back on after a power cut.)
   4. **Intel Virtualization Technology (VT-x)** and **VT-d** (Intel) or **SVM** / **AMD-V** and
      **IOMMU** (AMD): **Enabled**. (Makes the "Linux machine" screen and virtual machines fast.)
4. Choose **Save & Exit** (often **F10**), confirm with **Yes**.
5. To check afterwards, in a terminal: `ls /dev/kvm` - if it shows `/dev/kvm`, virtualization is on.

## 4. Router: give the server a fixed address (DHCP reservation)

1. On a computer or phone at home, open your router's page (its address and password are usually on
   a sticker on the router; the address is often the server's address with the last number set to 1).
2. Find **DHCP**, **LAN**, **Address reservation** or **Static lease**.
3. Add a reservation: choose the server from the list (its name is SERVER) or type its network card
   address (MAC), and the address **SERVER-IP**.
4. Save. The server keeps this address forever, so the apps always find it.

## 5. Router: send all DNS to the server (ad blocker for the whole house)

Do step 4 first.

1. In the router's page find **DHCP** / **LAN** settings, the **DNS server** fields.
2. Set **DNS 1** = **SERVER-IP**. Leave DNS 2 **empty** (if you put another DNS there, some ads
   come back). If the router has no such field, use **WAN > DNS** instead.
3. Save. Phones and computers pick it up the next time they connect (switch Wi-Fi off and on).
4. Check: open `http://SERVER-IP:3003` (AdGuard Home, login in `credentials.txt`); the
   **Dashboard** should show queries from several devices.
5. If the internet ever stops working because the server is off: set the router's DNS back to
   automatic.

## 6. Cloudflare: public hostnames (reach things away from home)

Only if you use a Cloudflare named tunnel.

1. Go to <https://one.dash.cloudflare.com> and log in.
2. **Networks > Tunnels**, click your tunnel, tab **Public hostname**.
3. The main one (**DOMAIN**) must point to **`http://localhost:8791`** - *not* a LAN address.
4. Optional extra hostnames (**Add a public hostname**), each with *Type* HTTP:
   - `jellyfin.DOMAIN` -> `localhost:8096` (films away from home)
   - `ha.DOMAIN` -> `localhost:8123` (Home Assistant; needed for the free Google Home way, step 9)
   - `photos.DOMAIN` -> `localhost:2283` (Immich app away from home)
5. Save. Never run a second copy of the tunnel on another computer: two connectors on one tunnel
   take turns answering and you get errors.

## 7. Tailscale (private VPN: full speed for big files away from home)

Tailscale runs in Docker on the server; it only needs your login once.

1. In a terminal on the server: `docker exec tailscale tailscale up --hostname=SERVER --accept-dns=false`
   (if the installer used the normal package instead: `sudo tailscale up`)
2. It prints a link `https://login.tailscale.com/a/...`. Open it on your phone or PC and log in with
   your Tailscale account (Google / Microsoft / GitHub). Press **Connect**.
3. Open <https://login.tailscale.com/admin/machines>, click the **...** next to SERVER and choose
   **Disable key expiry** (otherwise it logs out after some months).
4. Install the Tailscale app on your phone and log in with the same account. The Homelab app then
   uses Tailscale by itself for big files when you are away.

## 8. Jellyfin on the TV and phone

1. On the TV (Android TV / Google TV / Fire TV / LG / Samsung) open the app store, install
   **Jellyfin**.
2. Open it, **Add server**, type `http://SERVER-IP:8096`.
3. Log in as **ME** with the Jellyfin password from `credentials.txt`.
4. Same on the phone (Jellyfin app from the Play Store).
5. Films go in `~/Movies`, music in `~/Music`, audiobooks in `~/Books` on the server; Jellyfin finds
   new files by itself.

## 9. Google Home <-> Home Assistant

You need your Google account; choose ONE way.

**Easy way (paid, ~6 EUR/month, Home Assistant Cloud / Nabu Casa):**
1. Open `http://SERVER-IP:8123`, log in as **ME**.
2. **Settings > Home Assistant Cloud**, create an account / sign in, start the subscription.
3. Switch **Google Assistant** on; choose which devices Google may see.
4. On your phone, Google Home app: **+ > Device > Works with Google**, search
   **Home Assistant Cloud by Nabu Casa**, log in. Your devices appear in Google Home.

**Free way (more work):**
1. Make `ha.DOMAIN` in Cloudflare (step 6).
2. In `~/services/homeassistant/config/configuration.yaml` add:
   ```yaml
   http:
     use_x_forwarded_for: true
     trusted_proxies:
       - 127.0.0.1
       - ::1
   ```
   then `docker restart homeassistant`.
3. Follow <https://www.home-assistant.io/integrations/google_assistant/> ("Manual setup"): make a
   Google Cloud project and a "cloud-to-cloud" smart home integration that points at
   `https://ha.DOMAIN`.

## 10. Ring (doorbell / cameras)

The server already runs **ring-mqtt**; it needs your Ring login once.

1. On a computer or phone at home open `http://SERVER-IP:55123`.
2. Type your Ring e-mail and password, then the code Ring sends you (SMS / e-mail / app).
3. That's all: the login is kept on the server and renews itself. Motion and doorbell presses now
   show up as Homelab alerts, with a short local video clip, and in Home Assistant as devices.
4. Live view in a video player (e.g. VLC): `rtsp://rtsp:PASSWORD@SERVER-IP:8554/<camera>_live`
   (the password is the "Ring RTSP" line in `credentials.txt`).
5. Ring's own recordings need a paid Ring Protect plan; the local clips do not.

## 11. ESP32-C5 voice satellite (microphone for "Ok Nabu")

1. Plug the ESP32-C5 board into a PC with a USB cable.
2. On that PC open `http://SERVER-IP:6052` (ESPHome) in **Chrome or Edge** (they can flash over USB).
3. **+ New device**, give it a name (e.g. `kitchen-voice`), type your Wi-Fi name and password, choose
   **ESP32-C5**.
4. **Edit** the device and add the voice parts (the I2S microphone pins of your board) - start from
   the example at <https://esphome.io/components/voice_assistant/> (`i2s_audio`, `microphone`,
   `voice_assistant` with `use_wake_word: true`).
5. **Install > Plug into this computer**, pick the board's USB port. Later updates go over Wi-Fi.
6. In Home Assistant: **Settings > Devices & services**, the new ESPHome device appears -
   **Configure**. Then on the device page set its **Assistant** to the local voice assistant.
7. Say "Ok Nabu" and a command.

## 12. UPS (battery backup) + NUT

So the server shuts down cleanly when the power is out for a long time.

1. Connect the UPS's USB cable to the server.
2. In a terminal: `sudo apt install nut`
3. Find it: `sudo nut-scanner -U` - copy the block it prints.
4. `sudo nano /etc/nut/ups.conf`, paste the block at the end, change the first line to `[ups]`.
   Save: Ctrl+O, Enter, Ctrl+X.
5. `sudo nano /etc/nut/nut.conf` - set `MODE=standalone`.
6. `sudo nano /etc/nut/upsd.users` - add:
   ```
   [monuser]
     password = choose-a-password
     upsmon primary
   ```
7. `sudo nano /etc/nut/upsmon.conf` - add: `MONITOR ups@localhost 1 monuser choose-a-password primary`
8. `sudo systemctl restart nut-server nut-monitor`
9. Check: `upsc ups` shows the battery charge. Home Assistant can show it too:
   **Add integration > Network UPS Tools (NUT)**, host `SERVER-IP`, port 3493, the user above.

## 13. Wireless adb pairing (to read the T1000 Companion crash log)

1. On the phone: **Settings > About phone**, tap **Build number** 7 times (developer options on).
2. **Settings > System > Developer options > Wireless debugging**: on. The phone must be on the same
   Wi-Fi as the server.
3. Tap **Pair device with pairing code**. The phone shows an address `IP:PORT` and a 6-digit code.
4. On the server: `adb pair IP:PORT` and type the code.
5. Back on the Wireless debugging screen, note the address under **IP address & Port** (a different
   port), then on the server: `adb connect IP:PORT2`
6. Start the T1000 Companion app until it crashes, then on the server:
   `adb logcat -d > ~/t1000-crash.txt` - and tell Claude the file is there.
7. Switch Wireless debugging off again when done.

## 14. Claude Code login on the server (if the claude services are installed)

1. In a terminal on the server type `claude` and follow the login link.
2. Then: `systemctl --user restart claude-remote`

## 15. Gaming PC: wake / sleep from the phone, and its graphics card for AI

What you get: the phone wakes the gaming PC, starts Sunshine and opens Moonlight with one button;
the PC goes to sleep by itself when nobody uses it (you switch this on); and while it is on, its
graphics card does the heavy AI work for the server (photo tags, Immich faces/search, subtitles).

**A. BIOS of the gaming PC (once, needs its screen and keyboard)**
1. Connect the PC to the router with a **network cable** (waking over Wi-Fi does not work).
2. Restart it and keep tapping **Del** (or **F2**) until the BIOS opens.
3. Set **Wake on LAN** / **Power On By PCI-E** / **Resume by PCI-E Device** to **Enabled**
   (ASUS: Advanced > APM; MSI: Settings > Advanced > Wake Up Event Setup; Gigabyte: Settings > Platform Power).
4. Set **ErP Ready** / **EuP** / **Deep Sleep** to **Disabled**.
5. **F10**, Yes (save and exit).

**B. The installer on the gaming PC**
1. Plug the backup USB drive (pen) into the PC, open the folder **gaming-pc-helper**
   (or copy the folder `tools/gaming-pc` from the server).
2. Double-click **Install Homelab PC helper.bat**, say **Yes** to "allow changes".
3. Wait. It sets up the helper, Wake-on-LAN, the firewall (home network only), Sunshine, Ollama with
   the AI models (several GB) and Docker Desktop. If it says Docker Desktop was just installed:
   restart the PC, open Docker Desktop once (accept, WSL 2, tick "Start Docker Desktop when you sign
   in"), then double-click the installer **again**.
4. At the end it shows a **6-digit pairing code** (also in "Homelab pairing code.txt" on the desktop),
   plus a short "Still to do" list.

**C. Pair it with the phone**
1. Homelab app > **Server** > **Gaming PC**.
2. Tap **Find the PC** (or type its address), type the code, tap **Pair**.
3. Switch on **Sleep when nobody uses it** and pick the minutes (45 is a good start).

**D. Sunshine + Moonlight (once)**
1. On the PC open `https://localhost:47990` (continue past the certificate warning), choose a user
   name and password.
2. On the phone install **Moonlight**, add the PC, and type the PIN it shows into that Sunshine page.
3. From then on: Server > Gaming PC > **Play** wakes it, starts Sunshine and opens Moonlight.

Tip: the helper starts when you **log in** on the PC. After a wake from *sleep* that is automatic; after
a full *shut down* log in once, or let Windows log in by itself (Win+R, `netplwiz`).

---
If something here does not work, the server's own notes are in `docs/LINUX-SERVER-HANDOFF.md`
(private copy) and the installer's list of manual downloads is `bash install-everything.sh --manual`.
