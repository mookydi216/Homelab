# Homelab

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Your own PC as a small private server, used from an **Android phone**, a **Wear OS watch**, **retro handhelds**,
a **desktop app** (Windows / Linux), any **browser** and a portable **USB pen**. Everything between your devices and
your PC is encrypted end to end and goes nowhere else.

![The phone app in the Forest look: servers, find my watch, sync and command](docs/screenshots/theme-forest.png)

<sub>More looks: [Basic](docs/screenshots/theme-basic.png) · [Sand](docs/screenshots/theme-sand.png) ·
[Tactical](docs/screenshots/theme-tactical.png) · [High-tech](docs/screenshots/theme-hightech.png)</sub>

## Install

### On Linux (Ubuntu 22.04 or newer, Debian 12 or newer)

1. Download `install-homelab-linux.sh` from the [newest release](../../releases/latest).
2. Run it as your normal user:

       bash install-homelab-linux.sh

A menu asks which parts you want: films and music (Jellyfin), photos (Immich), documents (Paperless), torrents, an ad
blocker, a smart home and more. Everything needed is installed, and passwords are made on your PC and written to
`~/services/credentials.txt`. `--none` installs only Homelab itself, `--yes` takes the usual parts without asking,
`--help` shows the rest. It can be run again at any time.

### On Windows (WSL 2)

- **No Ubuntu on the PC yet:** download `homelab-wsl.zip`, unpack it and start **Install Homelab.cmd**.
- **Ubuntu is there already:** run `bash install-homelab-wsl.sh` in its window.

This also lets devices on your own Wi-Fi through the Windows firewall and starts Homelab when you sign in. With
Windows 11 22H2 or newer the server has the PC's own address; on older versions, use Tailscale or the tunnel for the
phone.

### After that

1. Open `http://localhost:8791` on the PC.
2. Install `homelab-phone-….apk` on the phone.
3. On the PC run `cd ~/homelab/agent && ./pair.sh`: it shows five words. In the app choose *Add a server*, pick your PC
   and type them.

Without internet on the PC, put `homelab-linux.zip` or `homelab-wsl.zip` beside the script. What only you can do
(router, tunnel, Tailscale login) is in [docs/OWNER-TODO-GUIDE.md](docs/OWNER-TODO-GUIDE.md).

## Updates

The phone's *Settings, App updates* page looks for new versions on this page. An update brings the server and the
apps together, so they always fit. The server checks every file, keeps a copy of the old version and goes back to it
by itself when the new one does not start. The phone and the watch then get their apps from your server.

## Handhelds

`retro/` holds the app for retro handhelds: saves, games and pictures between the handheld and the server. Two more
projects for dArkOS consoles have their own pages:

- [Quick panel](https://github.com/mookydi216/darkos-quick-panel): quick settings, performance and saves over any game
- [Homelab Home](https://github.com/mookydi216/darkos-homelab-home): a main menu in the style of the Steam Deck

## What is in here

| Folder | What |
|---|---|
| `agent/` | the server (Python): web page, library, files, backups, all routes |
| `phone/`, `watch/`, `finder/` | the Android and Wear OS apps (Kotlin). `lite/` is an older, smaller phone app |
| `desktop/`, `pen/` | the desktop app and the USB pen |
| `retro/` | the handheld app and the quick panel |
| `firmware/` | the room microphone (ESP32) |
| `tools/` | installers, services, the release packer |
| `docs/` | guides |

Guides: **`Homelab-Watch-Guide.pdf`** (everything) and **`Homelab-Pen-Guide.pdf`** (the pen).

## What it does

| | Watch | Phone | Desktop app | Web UI |
|---|---|---|---|---|
| Live CPU / RAM / disk / temperature / network / GPU | ✓ | ✓ + 1-hour charts | ✓ | ✓ |
| Docker, web-app health, your action buttons, processes | ✓ | ✓ | ✓ | ✓ |
| Power: sleep / restart / shut down, **Wake-on-LAN** | ✓ | ✓ | ✓ | ✓ |
| **Ask Claude** (Claude Code on the server, approves each tool) | ✓ voice | ✓ chat | — | ✓ chat |
| Gaming PC: wake + Sunshine ready for **Moonlight**, Steam library + friends | ✓ | ✓ Game night | ✓ Moonlight | — |
| SMART disk health, backups, systemd services, network map, schedules | ✓ | ✓ | — | — |
| **Approve** web / desktop / pen sign-ins (manager devices only) | ✓ | ✓ | — | — |
| **Backups** of folders and the cloud (restic: USB drive, SFTP, S3, B2; N versions; restore from the phone) | — | ✓ | — | — |
| **Shared albums** between accounts (view only or can add photos) | — | ✓ | — | — |
| **Share links** to a file or folder for people without an account (expiry, password, download limit, uploads) | — | ✓ | — | — |
| **Private cloud** per account (storage limit with warnings at 80 % / 95 %, trash + restore + empty) | — | ✓ | ✓ | ✓ (account sign-in) |
| **Web sign-in per account** (iPhone / any browser): own files, gallery + photo editor, albums, shared tiles | — | approves | — | ✓ |
| **Accounts**: create, permissions, storage limit, password, delete (managers) | — | ✓ | — | — |
| **Auto-sync** camera / folders, **card import**, **gallery + editor** (filter All / Photos / Videos / Screenshots), video thumbnails, play and convert (with ffmpeg) | — | ✓ | folder sync + gallery | — |
| **Choose where photos are stored on the PC**: any drive and folder per account (free space shown), keep or move the existing files, file new photos by phone / year / month — [details](docs/PHOTO-DESTINATION.md) | — | ✓ (managers) | — | — |
| Gallery: **select several** → download, **convert** (HEIC→JPEG/PNG/WebP), **stack** (less noise / no passers-by) | — | ✓ | ✓ | — |
| **Photo editor**: crop, rotate, flip, size, format, quality, exposure, colour, filters, live preview; batch resize / convert | — | ✓ | — | — |
| **SSH terminal** into the server (through the encrypted channel, port 22 stays closed) | — | ✓ | — | — |
| **Reconnect** and **Restart agent** buttons | — | ✓ | — | — |
| **Module tiles** (weather station, camera, alarm, links, **Home Assistant** lights / switches / sensors / scenes — set up by a manager) | ✓ | ✓ | ✓ | — |
| **Remote desktop** of the server (RustDesk / RDP / Moonlight) | — | — | ✓ | — |
| **Updates itself** from your own server, with an "Update available" banner | ✓ | ✓ | ✓ | — |
| **Send an app update to everyone** from the phone (managers) | — | ✓ | — | — |
| **Update the server** in place (PC: `update.bat` / `update.sh`; phone: send the release zip) — nothing lost, rolls back by itself | — | ✓ | — | — |
| **Find my watch** (topo map, Locate now, Follow, silence) | shares | ✓ (+ Watch Finder app) | ✓ | — |
| Manager: devices, lockdown, accounts, **two-drive mirror**, **SSH keys** | lockdown | ✓ | SSH key set-up | — |
| **Book reader** (epub, mobi, azw3, fb2, pdf, cbz, djvu, rar...; dark mode, bookmarks, your place saved on the server) **+ listen to it** (on-device TTS, per-character voices, optional local-AI reading plan) | — | ✓ (in-app) + Homelab Books app | — | ✓ |
| **Download videos from YouTube** straight into the Movies library (background job, needs ffmpeg) | — | ✓ | — | — |
| **Claude chat per account** (basic = no tools, full = a manager approves each tool) | — | ✓ + Homelab Claude app | — | ✓ |
| **Screens**: server desktop, Gaming PC (VNC or Moonlight game stream), Linux test machine, remote browser, with mouse + keyboard | — | ✓ (in-app) | — | ✓ |
| **Nikon camera** over Wi-Fi: live view, shutter, focus, download, stack | — | ✓ (in-app) | — | ✓ |
| **Protection**: ad / tracker blocker for the phone's DNS | — | ✓ | — | — |
| **Receive links**, Uploader accounts, movies + music streaming | — | ✓ | — | ✓ |
| Five looks: Basic, Forest, Sand, Tactical, High-tech | ✓ | ✓ | ✓ | ✓ |

The **pen** (`pen/`) reaches your PC from a borrowed computer — dashboard, files, terminal, a Linux VM,
an encrypted vault — and leaves nothing behind. It needs the pen's key, one password, and an Approve
on your phone/watch.

## How it fits together

```
watch / phone / desktop app ──AES-256-GCM, end to end──▶  agent on your PC (port 8791)
pen ─────────────────────────(own key, approval-gated)──▶   ├─ stats, Docker, apps, actions, power
browser ──https tunnel──▶ web UI (password proof + approval)├─ profiles, cloud, sync, media, locator
                                                             ├─ security: managers, approvals, lockdown
   at home: straight over Wi-Fi                              └─ Claude Code (Agent SDK), asks per tool
   away:    Cloudflare tunnel (quick or your own domain) or Tailscale
```

* **Pairing:** the server prints five words; say/type them on the device. The key is handed over
  encrypted and never travels in the clear. Desktop app, pen and Watch Finder get their **own,
  narrower keys**, so the server knows what each client is. A **manager phone or watch** can show
  fresh words too (phone: Manager → **Pair a device**; watch: Manager → **Pair a new device**), so you
  can add a device away from the PC; the words only ever travel inside the encrypted channel.
* **Own key per device:** every phone and watch gets its **own key** when it pairs (older ones are
  upgraded on their next connect). A manager can revoke one device's key (phone → Manager → Devices →
  Revoke its key) without re-pairing the others.
* **Strict security** (`security_enforce = true`, offered by the installer, on for a fresh install):
  the shared token is refused over the network, so only devices with their own key get in. ⚠ Phones
  and watches with app version 1 can't connect while it's on — install the new APKs and pair again.
* **Alert rules** (Manager → Alert rules): disk and temperature limits (per disk too), which containers
  to watch, quiet hours, and new alerts by **email** or **Telegram** too.
* **Push alerts without Google:** the agent is its own UnifiedPush server at `<your address>/push`.
  Install **ntfy** (F-Droid) on the phone, set its default server to that address (Settings → Alerts →
  Push shows it, with Copy), and pick *Push* in the app's alert settings: alerts and approval requests
  then arrive within seconds with the app closed and no connection of its own. A push only says
  "something changed"; the app fetches the details through the encrypted channel. ntfy.sh works too.
* **Wrong passwords:** after 5 wrong account passwords (or 3 wrong master control codes) that device is
  **blocked** — even the right password is refused — until a manager presses **Unblock** (phone →
  Manager → Devices) or you run `agent.py unblock` on the PC. Other devices are not affected, a restart
  doesn't clear it, and `agent.py lockdown lift` on the PC always works.
* **Approvals:** the web UI, desktop app and pen only open after an **Approve on a manager phone or
  watch**. Make your phone and watch managers in the phone app → Manager → Devices, or on a manager watch →
  Manager → tap a device → Make manager / Remove manager. The last active manager can never be removed.
* **Web UI:** the password is never sent (challenge-response), no cookies, nonce-based CSP, and plain
  http from another LAN device is refused — use the https tunnel.
* **Accounts in the browser:** anyone with a cloud account (an iPhone, a laptop) can sign in to the web
  UI with the account name and its own password, and gets only that account's page: its files (upload,
  download, folders, trash, share links), photos with the editor, albums and the tiles shared with it —
  never the PC's controls, Claude or the manager screens. A manager approves each sign-in like any other.
  Works even with no web UI password set; `web_accounts = false` in config.toml turns it off.
* **Restarts:** the free quick tunnel runs as its own small service ("Homelab Tunnel" task /
  `homelab-tunnel.service`), so **restarting or updating the agent keeps the same address**. It changes
  only when the PC itself restarts or the tunnel drops; at home the apps then pick up the new one
  automatically. A named tunnel on your own domain never changes.

## 1. Server

Copy the `agent` folder to the PC that will be the server.

| | Install | Pairing words | Restart | Logs |
|---|---|---|---|---|
| **Windows** | double-click `Setup Homelab Server.bat` (or `install-windows.ps1` as Administrator) | `pair.bat` / Start menu "Pair Homelab Watch" | `restart.bat` / Start menu "Restart Homelab Server" | `C:\ProgramData\HomelabAgent\agent.log` |
| **Linux** (Ubuntu/Debian) | `./install.sh` as your normal user (or `python3 setup-server.py`) | `./pair.sh` | `./restart.sh` (or `sudo systemctl restart homelab-agent`) | `journalctl -u homelab-agent -f` |
| **macOS** | double-click `Setup Homelab Server.command` | `./pair.sh` | — | — |

On a **fresh install** both installers ask the same things: how to reach the PC away from home (Wi-Fi
only / your own domain via a Cloudflare named tunnel / Tailscale / free quick tunnel), optional features
(web UI password, Ask Claude, Steam, backup folders, action buttons), an optional pen home password, and
then show the **master control code** (write it down) and the pairing words. If there is no account
yet, they offer to create **your cloud account** (name, password, optional storage limit) so the phone
can sign in to Cloud straight away. They also ask about
**strict security** (see above) and put the newest phone/watch/desktop apps on the server so devices can
update themselves.

**Checking it all worked:** open the web UI (needs a web password set above) and go to **More → Setup
checklist** (or `/ui/setup` directly, even before any phone is paired) for a live pass/fail list of
what's configured — web password, reachable away from home, a manager paired, something has connected,
a backup plan, the retro library.

**A device can also pair with just this server's address and the web password**, instead of standing at
the PC for spoken pairing words — the retro handheld client (section 5) uses this, and it reuses the
same challenge/proof/manager-approval pipeline as a browser sign-in, so it's no less safe.

**Re-running** an installer on a PC that already has the agent repairs and updates it **without asking
for passwords or features again**: your settings, passwords, accounts and master code are kept. It asks
just two questions — *change how you reach this PC away from home?* and *make a NEW master control code?*
(the current one keeps working if you say no) — and offers the pairing words. Options:
`install-windows.ps1 -Features` / `./install.sh --features` asks the optional-feature questions again;
`-Unattended` / `--yes` asks nothing and takes every default (for scripts and CI); add
`-Tunnel none|quick|https://…` / `--tunnel=…` and `-WebPassword …` / `--web-password=…` to choose those
without a question. An installer exits with an error when its final self-check finds a problem. CI runs
both installers this way on every push (install, restart, kill and recover, re-run, the menu).

* Windows also sets up Sunshine, Wake-on-LAN (Fast Startup off), a private-network firewall rule and the
  **"Homelab Agent" startup task**: it runs `python.exe agent.py --log agent.log` as SYSTEM at every boot
  (before anyone logs in), and a **watchdog** in the same task starts it again within 5 minutes if it
  ever stops. Start menu shortcuts: "Homelab Server Menu", "Restart Homelab Server" and "Add Homelab Account". Turn on
  Wake-on-LAN in the BIOS/UEFI too.
* Linux sets up a systemd service (starts at boot, restarted whenever it stops), a narrow sudoers rule (power, SMART reads, your listed services,
  SSH set-up), Wake-on-LAN at boot, Docker access, a LAN-only ufw rule and cloudflared, and can install
  the SSH server.
* Everything else lives in `config.toml` (fully commented example: `config.example.toml`).
* Optional extras: ClamAV (virus scan of new cloud files), a second drive for the mirror.

**The menu (easiest):** Windows: Start menu → **Homelab Server Menu** (or `homelab.bat` in
`C:\ProgramData\HomelabAgent`); Linux / macOS: `./homelab.sh` in the agent folder. Pick a number:

```
 1) Show pairing words (pair a phone/watch)    7) New master control code
 2) Status (is the server running?)            8) Tunnel / away-from-home address
 3) Restart the server                         9) Unblock a device
 4) Accounts (add / change / delete)          10) SSH on/off and keys
 5) Update the server                         11) Show the log
 6) Change passwords                          12) Uninstall
                                               0) Quit
```

Each item runs one of the commands below and comes back to the menu; on Windows only the items that
change the server ask for Administrator.

**Commands** (Windows: `venv\Scripts\python.exe agent.py …` in `C:\ProgramData\HomelabAgent`;
Linux: `~/.venvs/homelab-agent/bin/python agent.py …` in the agent folder). `agent.py help` lists them
all; the older names in brackets still work.

```
agent.py pair                       five pairing words (10 minutes, one use; works without admin)
agent.py status                     is the agent answering? (and which version)
agent.py restart                    stop the agent (old copies too), start it, wait until it answers
agent.py log [lines]                the newest lines of the agent's log
agent.py accounts                   guided menu: add an account, permissions, storage limit, password, delete
agent.py accounts list              accounts, their permissions and storage use      [profile, account]
agent.py accounts add anna family --quota 50GB
                                    new account (asks for its password); presets: cloud (default),
                                    family, viewer — or list permissions: view cloud media actions …
agent.py accounts perms anna cloud  change permissions;  accounts quota anna 20GB  (0 = unlimited)
agent.py accounts password anna     new password;  accounts rm anna [--files]  (--files deletes its cloud)
agent.py passwords                  menu: new web UI, pen, account password or master code
agent.py web-password               set / clear the web UI password                  [webpassword]
agent.py pen-password               home password for the pen                        [password]
agent.py master-code [new]          is one set? / a new master control code (works at once)  [master reset]
agent.py lockdown [on|off]          lockdown (no word = show it)
agent.py enroll <device-id> [name]  enrol a device by hand
agent.py unblock [--list | <device>] a device blocked after too many wrong passwords
agent.py ssh [enable|add|remove …]  SSH server + per-person keys (no word = status, and a menu)
agent.py update --from <folder>     update to the release in <folder>, keeping everything
agent.py tunnel [none|quick|https://…]  how devices reach this PC away from home (no word = ask)
agent.py publish-app <apk>          offer a newer phone / watch / Watch Finder app   [publish]
agent.py mirror [plan|--verify]     run the two-drive mirror
agent.py unfreeze-drive             after a drive swap                               [thaw]
agent.py export-fleet <file>        save config/device-keys/security/tokens as one password-protected file
agent.py import-fleet <file>        restore a fleet export onto this server (asks to confirm first)
agent.py export-migration <folder>  write identity + this server's own data, to move to a new server — see docs/MIGRATION.md
agent.py import-migration <folder>  bring that in on the new server (run after installing it there)
agent.py peer-offer                 let another Homelab server on the same Wi-Fi/hotspot copy this one for a few hours
agent.py peer-sync <address> <code> copy from that server directly, no drive — identity and/or data; run again to top up (docs/MIGRATION.md)
```

**Updating the server to a new version** — no uninstall, no questions; settings, passwords, accounts,
keys, pairing and data stay, only the program files change:

* **On the PC:** unzip the new `homelab-<version>.zip`, open its `agent` folder and double-click
  `update.bat` (Windows) or run `./update.sh` (Linux). Or from the installed agent:
  `agent.py update --from <new folder>`.
* **From the phone (managers):** Command → Manager → **App updates** → *Server* → **Choose the release
  zip…**. The server checks the zip against its own `SHA256SUMS`, refuses an older version, and
  restarts into the new one; the phone shows the new version when it reconnects.

Either way the current program files are backed up to `backup-<version>/` (the last two are kept), the
Python libraries are updated, the bundled phone / watch / desktop apps are offered to your devices, and
**if the new version doesn't start, the old one is put back and started by itself**. `agent.py status`
and the phone (Base → server → System) show the version that is running. A re-run of the installer is
only needed when a release says so.

`restart.bat` / `restart.sh` and `account.bat` / `account.sh` in the agent folder run `agent.py restart`
and `agent.py account` with the right Python (the `.bat` files ask for Administrator themselves).
Everything `agent.py account` does can also be done from the phone: Command → Manager → Accounts.

**If an app can't reach the server:** run `agent.py status`, then `restart.bat` / `./restart.sh`; if it
still doesn't answer, the last lines of `agent.log` (Windows) or `journalctl -u homelab-agent -n 50`
(Linux) say why. The installer prints them too when the agent doesn't start.

Uninstall (keeps your data unless you purge): `uninstall-windows.ps1 [-Reinstall|-Purge]` /
`./uninstall.sh [--reinstall|--purge]`.

## 2. Watch, phone, Watch Finder

Install the APKs from the release (or `apks/` in the server zip). On a phone, allow "install unknown
apps"; on a watch, use `adb install -r <apk>` over wireless debugging:

* `homelab-watch.apk` — on the watch: **Homelab → + Server** on home Wi-Fi, pick it, say the words.
  Add the **Homelab**, **Wake PC** and **Find my phone** tiles and the **Homelab CPU / alerts / servers online**
  complications on your watch face. Server → **Connection** shows/edits the tunnel and Wi-Fi address.
* `homelab-phone.apk` — tap **+**, pick the server, type the words. Then Manager → make your watch a manager.
* `watch-finder.apk` — optional: a phone app that can *only* see the watch's location.

The watch **reconnects by itself** when you come back to the app or it changes network; when it shows
Offline, **↻ Refresh** starts the connection over and finds the PC again on home Wi-Fi.

**Find my watch while it's connected to the phone:** Wear OS then sends the watch's traffic through the
phone (Bluetooth) and usually keeps the watch's own Wi-Fi off, so the position goes out over the
**tunnel**. With the installer's "Wi-Fi only" choice (no tunnel), the watch switches its own Wi-Fi on
just for each report while it is in range of home Wi-Fi ("via Wi-Fi" in the status line); out of
range it can't send. The status line under Find my watch shows which case you're in.

**Battery:** while the watch lies still its GPS stays off (only small heartbeats go out); at 20 % battery
reports come half as often, at 10 % only heartbeats. *Locate now* and boost always get a fresh fix.

In the phone app (managers):

* **Accounts** (Command → Manager → Accounts, or Cloud → Accounts): create an account with a password,
  pick a preset (Cloud / Family / Viewer) or single permissions, set a storage limit, change the
  password, delete it (optionally with its files). After creating one, the app offers to sign this phone in to it.
* **Photos** (Cloud → Gallery): **Select** several → Stack, Resize / convert, Edit; or the **Photo
  tools** tile. The **editor** has Adjust (exposure, contrast, warmth, hue, blur…), Filters (B&W, sepia,
  vivid, invert, auto), Crop & rotate, and Size & save (width/height, format, quality, keep or remove
  photo details/EXIF), with a live preview made on the server. Drag the crop box on the picture (or pull
  its corners), press and hold the picture to see the original, ↶ / ↷ undo and redo, and save your own
  presets (e.g. "Web 1920 / 85%"). Edits are saved as a new copy.
* **Terminal** (Command → Manager → Terminal): SSH into the server. It goes through the encrypted
  channel to the PC's own SSH server, so port 22 is never opened to the internet. The first time, tap
  "Turn on the SSH server" if needed and "Allow this phone" (adds this phone's own key under SSH keys).
  It is a **full terminal** (xterm, 256 colours): `top`, `htop`, `nano`, `less` work, it follows the
  screen size, and typing goes straight to the shell; the key row adds Ctrl, Esc, Tab, arrows, Home/End
  and PgUp/PgDn. **Line mode** brings back the type-a-line-and-Send input with history.
* **Reconnect** (↻ on Base, the server card, the server screen and Command) drops stale connections and
  finds the server again; the app also does this by itself when you come back to it or change network.
* **Restart agent** (Command → Power, or the server screen's menu) restarts the server program; the
  quick-tunnel address stays the same.

**Updates:** the server offers the newest phone / watch / Watch Finder app, and every device learns
about a new one **straight away** through its live connection: an **"⬆ Update available"** banner (on
Base and Command, on the watch's home list, at the top of Watch Finder) and a notification. With
automatic updates on (phone: Settings → App updates; watch: Settings) it installs by itself on Wi-Fi;
otherwise tap **Update**. The apps also check every 6 hours. The first update asks you to allow "install
unknown apps" for Homelab; on Android 12+ later ones can install without asking.

**Pass an update on to everyone from your phone** (managers): Command → Manager → **App updates**.
"Send this phone's app to everyone" uploads the Homelab app installed on this phone; "Choose an APK
file…" sends any Homelab APK (e.g. the watch or Finder APK from a release, saved on the phone). The
server only accepts a Homelab app that is **newer** than the one it offers and **signed with the same
key** — then every paired phone and watch gets the "Update available" banner. On the PC the same is
`agent.py publish <apk>`.

## 3. Desktop app (Windows / Linux)

Copy `desktop/` to the computer and run `run.bat` (Windows) or `./run.sh` (Linux; needs
`python3-venv`, and Chrome/Chromium/Edge for an app window — otherwise it opens in your browser).
Pair in **Servers**; every launch shows a code to approve on your phone/watch. Tabs: Status (+ module
tiles), Find watch, Cloud, Gallery (Select → download / convert / stack / delete), This PC (folder sync,
SSH, wake, **remote desktop**: RustDesk, RDP or Moonlight), Servers.

* With several servers, **Make main** picks the one that opens first and that the app updates from.
* **Start with this computer** (Servers tab) opens the app when you sign in, so folder sync keeps running.
* The app **updates itself** from your server (only changed files, hash-checked; Servers → "Update the
  desktop app automatically"). A banner offers **Update now** / **Restart now**.

## 4. The pen

See `pen/README.md` and `Homelab-Pen-Guide.pdf`. Make one with `pen/make-pen.bat` (or `make-pen.sh`).

## 5. Retro handhelds (R36H/dArkOS, Retroid-class/Armada OS, Steam Deck, ...)

See `retro/RETRO-GUIDE.md` for the full walkthrough. In short: copy `retro/` onto the device, install
`cryptography` (`pip3 install cryptography`), then pair with **just this server's address and the web
UI password** —

```sh
python3 retro-sync-client.py pair-password --server https://your-tunnel.trycloudflare.com --password "<web password>"
```

— or from the device's own menu (`retro-sync-client.py menu` → "Pair with this server"); if manager
approval is on, approve it on your phone/watch like any other sign-in. Then `retro-sync-client.py sync`
(or the cron/systemd wrappers in `retro/`) keeps ROMs, BIOS files, saves, favorites and scripts/configs
in sync across every handheld, with cross-device save history and a play-day heatmap in the web UI's
**More → Retro handhelds** page (`/ui/retro`).

## Files

```
agent/      the server: agent.py (FastAPI) + modules — secure (encrypted channel), security, profiles,
            cloud, library (sync/gallery), media, locator, storage (mirror), sshkeys, modules, scan,
            access + portable (pen), retro_sync + routes_retro (retro handhelds), webui_server
            (+ webui_app.html, webui_retro.html, webui_setup.html), fleet_export (export-fleet /
            import-fleet), service (start / stop / restart), terminal (the phone's SSH relay);
            installers, uninstallers, restart + account scripts; tests
watch/      Wear OS app (Kotlin, Compose for Wear, tile)
phone/      Android app (Kotlin, Material 3)
finder/     Watch Finder (location-only phone app)
desktop/    desktop app (Python; page.tpl.html is the source of page.html)
pen/        portable USB client + one-click maker
retro/      retro handheld client (retro-sync-client.py) + cron/systemd wrappers + RETRO-GUIDE.md
tools/      release packaging (make_release.py), desktop page generator (make_desktop_page.py)
docs/       screenshots
```

Tests: run any `agent/test_*.py` with the agent's Python (all pass on Windows and Linux), and
`pen/test_pen.py` + `pen/test_integration.py`.

Open-source components and licences: `CREDITS.md`. Contributing: `CONTRIBUTING.md`. Security reports:
`SECURITY.md`.

## Licence

MIT (see `LICENSE`). Third-party components keep their own licences (`CREDITS.md`).
