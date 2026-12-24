# Homelab Pen — portable client (Mode 1)

A small program you run **from a USB stick** on a borrowed computer, to reach **your own**
home agent: remote desktop, files, and (if you turn it on) a terminal. It is built for one
job — *use someone else's computer without logging into things or leaving personal data*.

* **Mode 1 only.** It runs from the pen. It **never installs anything** on the borrowed
  machine and never keeps running after you quit.
* **Leaves nothing behind.** Everything it writes on the borrowed computer goes in one
  app-owned temp folder that is **wiped when you exit** (and on Ctrl-C). It never touches
  pre-existing files, browser history, or OS/security logs.
* **Three-factor to connect**, so a lost *or copied* pen is useless on its own:
  1. **Pen passphrase** — unlocks the device key + token stored encrypted on the pen.
  2. **Home password** — checked by the agent; it never travels in the clear.
  3. **Phone/watch Approve** — the connection waits for you to approve, and fails closed
     if nobody does.
* **A copy can't connect.** USB files can always be copied — no software stops that — but
  the copy is useless: the token and the pen's Ed25519 key are stored encrypted under your
  passphrase, and the agent only trusts the pen's *enrolled* public key and checks a
  signature on every connect. No passphrase → nothing unlocks; un-enrolled key → refused.
* **Vault.** It can also hold your own files **encrypted on the pen**, usable with no
  network at all ("use the pen as a normal pen").

This is the client half of the Homelab agent (`../agent`). It reuses the same end-to-end
encryption and Wi-Fi pairing as the watch and phone apps.

## On the home agent, once

```bash
cd ~/homelab-agent
python agent.py password        # set the home password the pen will need
# add shares (and optionally a terminal) to config.toml — see config.example.toml:
#   [[shares]]  name = "Docs"  path = "~/share"  writable = true
#   shell = true                # only if you want a remote terminal
sudo systemctl restart homelab-agent
./pair.sh                       # prints five pairing words (valid 10 min, one use)
```

## On the pen

Copy the **contents of this `pen/` folder to the root of the USB stick** and start it yourself:

* **Windows:** double-click **`Start Homelab Pen.bat`**.
* **Linux / macOS:** `./run.sh`

The pen **never starts by itself**: there is no autorun, no AutoPlay entry and nothing is installed
on the PC. It runs only when you open it.

It opens a **graphical page in your browser** — nothing is installed on the borrowed
computer. (The launcher builds a private Python environment on the pen, `.runtime/`; the PC
needs Python 3.11+, and internet the first time — or drop cryptography wheels in
`pen/wheels/` for a fully offline first run.) Prefer the text menu? `run.bat cli` / `./run.sh cli`.

In the page:

1. **Set up this pen** — type the agent's Wi-Fi address (press **Find** to check it), the
   five pairing words, a pen passphrase and your home password, then **Enrol** and approve
   on your phone/watch. Once per pen.
2. **Connect** — pick a level (view / files / terminal), enter the pen passphrase + home
   password, and Approve on your phone/watch.
3. Use **Dashboard**, **Files** (download/upload), **Linux VM** / **RustDesk**, or the
   **Vault**. **Disconnect** / **Quit** ends the session and wipes the temp folder.

**Portable tools (one-tap remote desktop):** run `pen/tools/fetch-tools.ps1` (Windows) or
`pen/tools/fetch-tools.sh` (Linux) once, on the pen with internet, to download portable
Moonlight + RustDesk into `pen/tools/`. After that the Remote-desktop / RustDesk options
launch with nothing to install on the borrowed PC.

### Installing the server from the pen

The pen also carries the **agent** (server) in `homelab-agent/` next to it, so you can set up
a new machine straight from the stick:

* **Linux server:** copy `homelab-agent/` to it and run `./install.sh` (systemd service,
  sudoers for sleep/restart, Wake-on-LAN, cloudflared). Then `python agent.py password` and
  add `[[shares]]` to `config.toml`.
* **Windows PC:** run `install-windows.ps1` in an Administrator PowerShell.

See `../README.md` for the full server guide.

## Files

```
pen.py        the client (menu): setup, connect, dashboard, desktop, terminal, files, vault
channel.py    client side of the encrypted channel + pairing (mirror of agent/secure.py)
identity.py   the pen's Ed25519 key + token, encrypted under the pen passphrase
vault.py      encrypted file store on the pen (scrypt + AES-256-GCM)
run.sh/.bat   portable launchers (private runtime on the pen)
test_pen.py          offline tests (crypto, vault, identity, channel)
test_integration.py  spins up a throwaway agent and drives the full 3-factor flow
```

Agent side lives in `../agent`: `access.py` (devices, password, approvals, sessions) and
`portable.py` (restricted file transfer + opt-in terminal), wired into `agent.py`.

## Portable workspace (a desktop without rebooting the borrowed PC)

The **Workspace** menu runs a desktop **without a reboot** and without installing anything
on the host. Two options, both honest about the trade-offs:

* **Linux desktop VM (QEMU).** A real Linux desktop in a window, booted from a disk image
  **on the pen** (`vm/<name>.qcow2`). Apps and settings you install **persist in that image**.
  Drop a portable QEMU in `pen/tools/` (or have it on PATH) and a Linux ISO on the pen, set
  `linux.iso` in `workspace.toml`, and the pen creates the image and boots the installer the
  first time. Caveats: speed is bound by the USB — use a **USB 3.x SSD**, not a cheap flash
  stick — and hardware acceleration (whpx/kvm/hvf) needs privileges the borrowed PC may not
  give, in which case it falls back to slow software emulation. A Windows guest is possible
  the same way but heavy and licence-restricted, so this targets Linux.
* **RustDesk to your home PC.** Usually the better answer: leave your real desktop at home
  and reach it. Put a portable RustDesk in `pen/tools/`, set your home `peer_id`, and it
  connects — your apps, full speed, nothing to persist on the pen. Its config is kept on the
  pen so nothing is left in the host profile.

A full desktop OS "from a stick while the host keeps running, no reboot" can *only* mean a
VM (or remote-desktop to another machine) — a live-USB or Windows-To-Go both require booting
*from* the stick, which reboots the host. Settings in `pen/workspace.example.toml`.

## What this does **not** do

By design, matching the request: no self-installing agent on the borrowed computer, no
software that keeps running after the pen is pulled, no remote wipe of other machines, and
nothing that hides itself or deletes system logs. If you want a device to stay reachable
after the pen is gone, that is a different tool — this one is deliberately Mode 1 only.

## Security notes (honest limits)

* A **borrowed computer you don't trust can watch what you type** while the pen runs
  (keylogger, screen capture). The three-factor design limits the damage — the token is
  short-lived per session, the home password never crosses the wire, and a session dies on
  disconnect — but no portable client can make a compromised host safe. Treat the home
  password as something that host may see, and change it if you used a truly hostile PC.
* **Flash storage can be copied** byte-for-byte. The protection here is cryptographic
  (passphrase-locked key + server-side enrolment), not physical.
```
