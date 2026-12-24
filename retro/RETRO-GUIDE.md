# Homelab Retro — guide

Turn Homelab into a shelf for your retro handhelds and PC game streaming: a shared ROM library you
install from and delete back to on demand, saves that follow you between devices, scripts/configs
that update themselves, and a way to stream PC games to a handheld or TV.

Built for: **R36H running dArkOS** (and other ArkOS-family Linux firmwares), **Retroid-class
handhelds running Armada OS** (or ROCKNIX), **Steam Deck**, and anything else Linux-based with
python3. All of it rides on the same encrypted channel your phone/watch/pen already use — a retro
handheld is just one more device kind ("retro") that pairs once and gets its own key.

**Managing the library from a browser**: the web UI (More → Retro handhelds, or `/ui/retro`
directly) lets you browse and upload ROMs/BIOS files, see and restore earlier save versions, and
list paired handhelds - no more editing files on the server by hand, though that still works too.
An account needs the "retro" permission switch to see it; the owner/manager always can.

---

## 0. Server side (already part of your Homelab install)

Nothing to install - `retro_sync.py` / `routes_retro.py` are part of the agent. The library lives in
a `retro/` folder next to `config.toml` (`C:\ProgramData\HomelabAgent\retro\` on Windows, or
`~/homelab-agent/retro/` on Linux), created automatically on first use:

```
retro/
  roms/<system>/<file>     # your own ROM dumps, e.g. roms/snes/chrono_trigger.sfc
  bios/<system>/<file>     # BIOS/firmware a core needs, e.g. bios/psx/scph1001.bin
  pushed/                  # scripts/configs/remaps pushed to every device (put retro-sync-client.py + retro-sync.sh here)
  saves/                   # filled in automatically by sync - don't touch by hand
```

Drop your ROMs into `retro/roms/<system>/` (one subfolder per system) and copy this `retro/` folder's
`retro-sync-client.py` and `retro-sync.sh` into `retro/pushed/` so devices can also fetch the client
itself as an update later.

**Pairing a device needs no PC access at all** - once the web password is set
(`agent.py webpassword`, or the phone), any device can pair with just the server's address (tunnel
URL, LAN IP, or Tailscale host) and that password, the same way you'd sign into the web UI from a
browser. If manager approval is on (the default), approve it on your phone/watch exactly like a
browser sign-in - you'll see "Pair a retro · <name> · code 1234". No approval configured means it
just works the moment the password checks out. The old spoken-words flow (`./pair.sh`, five words,
ten-minute window) still exists too, for when you'd rather pair standing at the PC.

## 1. Quick install (do this) - R36H/dArkOS or Retroid/Armada OS/ROCKNIX

**No terminal needed, just clicking:**

1. Copy the whole `retro/` folder onto the device, to this **exact path** (the click-to-run files
   below assume it):
   * **R36H/dArkOS**: `/roms2/homelab-retro/` (or `/roms/homelab-retro/` on a single-SD setup).
   * **Retroid/Armada OS**: `~/homelab-retro/`.
2. **R36H**: also copy the one file `retro/ports/Install Homelab Retro.sh` into your existing
   `/roms2/ports/` (or `/roms/ports/`) folder - EmulationStation only scans that fixed folder for
   launchable scripts, separately from wherever you put everything else. Back on the main ES menu,
   go to **Ports -> Install Homelab Retro**. First time: asks for your server address and web
   password, sets everything up, then opens the on-device menu. Every time after: just opens the menu.
3. **Retroid/Armada OS**: open the `~/homelab-retro/` folder in the file manager and double-click
   **"Install Homelab Retro.desktop"** right there. The first run prompts for the server + password
   in a terminal window it opens itself; later double-clicks just open the menu. (Some KDE/Dolphin
   versions ask once whether to trust a new `.desktop` file, or need "Settings -> Confirmations ->
   confirm executing scripts" turned on to show that prompt at all instead of silently opening it
   as text - a one-time, per-device KDE quirk, not something this package controls.)

**Guaranteed fallback, if the click doesn't do anything** (open a terminal, same first file either way):
```sh
cd /roms2/homelab-retro   # or ~/homelab-retro on Armada OS
sh install.sh
```

That one script detects which of the two it's running on, installs the pip dependencies
(`cryptography`, and `pygame` for the graphical app below - each with the same ensurepip/pip3/pip
fallback chain, so a Python with no working pip still gets a clear "run this instead" message rather
than a silent failure), pairs with your server (prompts for the address + web password - no PC
access or spoken words needed), points itself at where **that platform actually keeps ROMs and
saves** (see below - dArkOS and EmuDeck/Armada lay them out differently), adds a **"Homelab Retro"
entry you can launch it from** (a Ports entry on dArkOS/EmulationStation, a desktop app in the
applications menu on Armada's KDE Plasma), and turns on **automatic background sync that survives a
reboot** (cron on dArkOS, a systemd user timer + `loginctl enable-linger` on Armada, so it starts
before you even log in). Re-running `sh install.sh` is safe - it only touches what it itself wrote.

**The graphical app (`retro-gui.py`):** a D-pad/button-navigable (and mouse/touch-friendly, for
Armada) screen - pair, sync, browse/install ROMs, see what's worth continuing, and a **Settings**
screen with a real on-screen folder browser to point ROM/save locations at exactly the right place
instead of typing a path blind, plus checkboxes for which save file patterns to sync. It's what the
click-to-run launchers open automatically when `pygame` installed; if it didn't (some minimal builds
don't have a C compiler to build it from source), they fall back to the plain text `menu` - pairing
and sync work identically either way, since the GUI never duplicates `retro-sync-client.py`'s logic,
it just runs the exact same commands as subprocesses and shows you their output.

**Updates over the Homelab connection, not just an SD-card re-copy:** `retro-sync-client.py`,
`retro-gui.py`, `retro-sync.sh` and `install.sh` are all "pushed" files (§3) - put a newer copy in
`retro/pushed/` next to `config.toml` on the server (same folder `agent.py` already serves ROMs/BIOS
from), and the next `sync` on every paired device - including the automatic background one - pulls
it down **and installs it over the live copy**, not just into a side folder nothing reads. No app
update mechanism, no APK, no re-flashing anything: just drop the file on the server.

Override anything it guesses wrong: `sh install.sh --platform darkos|armada --rom-root /path
--save-root /path --save-glob 'pattern' [...] --server https://... --password '...'`. Check what it
landed on (or change it later) with `python3 retro-sync-client.py config`.

**Where each platform actually keeps ROMs/saves (confirmed from each project's own docs/community
guides, not independently tested on real hardware here):**
* **dArkOS/ArkOS** - ROMs in `/roms2/<system>/` (or `/roms/<system>/` on single-SD setups), using
  EmulationStation's short system codes (`gba`, `snes`, `psx`, ...). Saves/states sit **right beside
  the ROM**, inside that same system folder (`/roms2/gba/Pokemon.srm` next to `Pokemon.gba`) - so
  `install.sh` points `rom_root` and `save_root` at the same place, with a glob of `*/*.srm
  */*.state */*.sav`.
* **EmuDeck/Armada OS (ROCKNIX-based)** - ROMs under `~/Emulation/roms/<system>/`. Saves are
  **centralized**, not split per system: all RetroArch `.srm`/`.state` files live flat in
  `~/Emulation/saves/retroarch/{saves,states}/` (a symlink into RetroArch's own Flatpak config), so
  `install.sh` sets `save_root` to that folder with a glob of `saves/*.srm saves/*.sav
  states/*.state`.
* If a system's folder name doesn't match what you see on your device, or saves aren't landing where
  expected, `--rom-root`/`--save-root`/`--save-glob` override whatever the script guessed.

## 2. Manual / advanced setup (what install.sh actually does, if you'd rather do it by hand)

1. Make sure `python3` and `pip` are on the device, then: `pip3 install cryptography`
2. Pair once - either from the device's own menu (`python3 retro-sync-client.py menu` →
   "Pair with this server", just type the server address and password), or from a terminal:
   ```sh
   python3 retro-sync-client.py pair-password --server https://your-tunnel.trycloudflare.com --password "<web password>"
   ```
   Add `--user yourname` only if you changed the web sign-in name from the default "admin". The old
   way, if you'd rather stand at the PC and use five spoken words instead of the password:
   ```sh
   python3 retro-sync-client.py pair --lan http://<your-pc-ip>:8791 --words "<the five words>"
   ```
3. Point the client at where ROMs/saves really live on this device (see the platform notes above):
   ```sh
   python3 retro-sync-client.py config --platform darkos --rom-root /roms2 --save-root /roms2 --save-glob '*/*.srm' '*/*.state'
   ```
4. **R36H/dArkOS** - install the cron job:
   ```sh
   crontab -e
   */20 * * * * /roms2/homelab-retro/retro-sync.sh >> /roms2/homelab-retro/retro-sync.log 2>&1
   ```
   `retro-sync.sh` wakes wifi (if it's off), runs one sync, then sleeps wifi again - see the
   WIFI_UP/WIFI_DOWN comments inside it if your dArkOS build uses different wifi tooling than
   `nmcli`/`connmanctl`/plain `ip link` (this hasn't been run against real R36H hardware yet - the
   server+client protocol is tested end-to-end, but the wifi on/off commands may need a tweak for
   your specific build). Add a launcher icon yourself by dropping a `.sh` file that `cd`s here and
   runs `retro-sync-client.py menu` into `/roms2/ports/` - EmulationStation's Ports system picks up
   any script there.
5. **Armada OS/ROCKNIX, Steam Deck, or any systemd Linux handheld** - install the timer (no on/off
   wifi dance needed - NetworkManager/iwd manage that on their own):
   ```sh
   mkdir -p ~/.config/systemd/user
   sed "s|%h/homelab-retro|$(pwd)|" homelab-retro-sync.service > ~/.config/systemd/user/homelab-retro-sync.service
   cp homelab-retro-sync.timer ~/.config/systemd/user/
   systemctl --user enable --now homelab-retro-sync.timer
   loginctl enable-linger "$(whoami)"   # so it still starts at boot before you log in
   ```
   Add a menu entry yourself with a `.desktop` file in `~/.local/share/applications/` (`Exec=python3
   /path/to/retro-sync-client.py menu`, `Terminal=true` so the desktop opens its own terminal for it).

## 3. What syncs, and how conflicts are handled

* **Scripts/configs** (`retro/pushed/` on the server) - hash-diffed, like the desktop app's
  self-update: only changed files are re-downloaded.
* **Saves** - matched by their path relative to the device's save folder (`saves/*.srm`,
  `states/*.state` by default - pass `--save-root` / `--save-glob` to point at RetroArch's real
  folders). Each save slot has a version number that **only the server ever increases** - it's the
  source of truth for "which save is newest," not any device's clock (see below), and change
  detection is by content hash, not file time, so two real saves written in the same second still
  both sync. If a pull would overwrite a local file that also changed, the old copy is kept as
  `name.srm.conflict-<timestamp>` instead of being silently lost. The server also keeps the last 5
  versions of every slot, conflict or not - `saves-history SLOT` lists them, `saves-restore SLOT N`
  writes an old one back to disk (run `sync` afterward to share that restore with other devices too).
* **Favorites/playlists** - a `favorites.json` next to the client, if you keep one, syncs the same
  way a save does (its own slot, versioned, conflict-safe) - no separate setup needed.
* **BIOS files** - `retro/bios/<system>/` on the server, hash-diffed like scripts/configs: replace a
  BIOS there and every device picks up the change on its next sync, into `./bios/<system>/` locally.
* **ROM library** - `roms` lists what's available, `install SYSTEM NAME` downloads one into
  `./roms/SYSTEM/NAME` on the device, `remove SYSTEM NAME` deletes the local copy only (the library
  on Homelab keeps the master). Point your emulator's ROM folder at `./roms/`.
* **Input remaps / core options / shader presets** - drop them in `retro/pushed/` alongside the
  scripts (`.rmp`, `.opt`, `.glslp` are allowed there too) and they sync the same hash-diffed way.
* **Multiple people sharing a handheld or library** - `retro-sync-client.py profile NAME` sets a
  default; every `sync` after that keeps that person's saves in their own namespace (another
  profile's saves never land on your device). `profile` with no name shows the current one. Leave
  it unset to keep today's single shared namespace.
* **Continue on another device** - `retro-sync-client.py continue` (or the menu's "What can I
  continue?") says what's worth picking up right now - the last save synced, by which device, how
  long ago - without needing to run a fresh sync first. A `sync` that pulls a save someone else
  just pushed also prints it immediately, so the moment you switch devices it's obvious what to
  resume.
* **Play-day activity** - every save push counts toward a day in the web UI's Retro -> Activity tab,
  a GitHub-style heatmap of the last year. Nothing to turn on; it's just reading what sync already does.
* **Smart sync scheduling** - once a device has ~10 real save pushes of history, `retro-sync.sh`
  stops waking wifi during hours that have never seen a save, and only checks again after it's been
  quiet for over 2 hours (so a changed routine isn't stuck being skipped forever). This is the actual
  power-saving behind the original "only check now and then" idea - skipping the wifi-wake itself,
  not just the network call after it's already up.

## 4. The R36H has no RTC - what that means and what's done about it

R36H (and most budget Anbernic-family boards) have **no battery-backed real-time clock** - the clock
resets every power cycle. Every `sync` call:
1. If the device's current clock looks impossible (before 2026), jumps to the last known-good time
   saved on a previous sync, so it's at least close before there's even a network connection.
2. Once connected, sets the clock exactly from the server's `/v1/retro/time`.

More importantly: **save ordering never depends on the device's clock at all.** The version counter
on the server is the only thing that decides "newest," so even a device that's been off for a month
and boots up thinking it's 1970 still syncs its saves correctly - the timestamp is only used for the
human-readable "updated 3 days ago" label, never for picking a winner.

## 5. PC game streaming (Sunshine + Moonshine/Moonlight)

Homelab already monitors/controls Sunshine on your PC (start/stop, streaming state - that's the
`sunshine` toggle already in the web UI). What's new here is `GET /v1/retro/streaming`, which hands a
device the address to actually point Moonshine/Moonlight at:

```sh
python3 retro-sync-client.py streaming
```

* **On the home network**: connects straight to the PC's LAN IP - works out of the box.
* **Away from home**: needs **Tailscale** (`tailscale_url` in `config.toml`, same setting the
  phone/watch tunnel fallback already uses) - Tailscale carries Moonlight's raw UDP video stream
  end-to-end. The **Cloudflare tunnel does not** (it's an HTTP tunnel; Sunshine's video/audio/input
  are UDP on several ports) - the Homelab tunnel still reaches this API to ask "where's the PC?", it
  just can't carry the stream itself. If you want streaming away from home, turn Tailscale on.

---

## Open items (built and tested against a live server, not yet run on real hardware)

* The wifi on/off commands in `retro-sync.sh` are best-effort guesses at dArkOS's tooling - confirm
  or fix once you can test on the actual R36H.
* The on-device UI is a plain text menu (`menu` command, meant for an EmulationStation "Port"
  shortcut) - a menu entry *inside* RetroArch itself (not just launchable alongside it) would be
  the natural next step once the core sync is proven on hardware.
* Steam Deck: same systemd path as Armada OS should work in Desktop Mode, untested.
* `install.sh`'s dArkOS/Armada auto-detection, the exact `ports`/`.desktop` folder names, and the
  default ROM/save paths it guesses are grounded in each project's own docs and community setup
  guides, not confirmed against this project's own real hardware - override with `--rom-root`/
  `--save-root`/`--save-glob`/`--platform` if what it picked doesn't match what you see on the device.
* The click-to-run launchers (`ports/Install Homelab Retro.sh`, `Install Homelab Retro.desktop`)
  assume the exact install paths above and that ES scans `/roms2/ports/` (or `/roms/ports/`) and
  that Dolphin can launch a `.desktop` file from a regular folder - real on real-hardware ArkOS
  builds and KDE versions vary (some need a settings change before they'll even offer to run a
  script/`.desktop` file instead of opening it as text). The terminal fallback (`sh install.sh`)
  always works regardless.
