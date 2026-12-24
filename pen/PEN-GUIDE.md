# Homelab Pen — guide

Use **your own** computers from a USB stick on a **borrowed** PC: remote desktop, files and (if you
turn it on) a terminal — **without logging into anything or leaving personal data behind**.

* Runs entirely from the pen. It **never installs anything** on the borrowed PC and never keeps
  running after you quit.
* Everything it writes goes in one app-owned temp folder that is **wiped when you exit** (and on
  Ctrl-C). It never touches existing files, browser history, or OS/security logs.
* **One password + an approval.** To connect you need the pen's enrolled key (on the stick), **one
  password** (it unlocks the pen *and* proves your home password), and a tap on your **watch/phone**.
  A lost or copied stick is useless on its own — the key and token are encrypted under your password,
  and the agent only trusts the pen's enrolled key and a fresh signature every time.

---

## 0. Once, on your home server/PC — the agent

```bash
cd ~/homelab-agent
./install.sh                 # installs everything; asks how to reach it from away (see below)
python agent.py password     # set THE password (use the same one you'll set on the pen)
./pair.sh                    # prints five pairing words (valid 10 min, one use)
```

**Reaching it from a borrowed PC (away from home).** `install.sh` asks how:
1. Free Cloudflare quick tunnel — easiest, but the address changes on every restart.
2. **Your own permanent domain** (Cloudflare named tunnel) — a fixed `https://homelab.yourdomain.com`.
   Best for the pen: it works in any browser on any PC with **nothing to install**.
3. Tailscale — a fixed `...ts.net` address (great for your own devices, but needs the Tailscale app
   installed on each machine, so **not** ideal for a borrowed PC).
4. Home Wi-Fi only.

For the pen used away from home, pick **2 (named tunnel on your domain)** so the address never changes
and the borrowed PC needs no software.

## 1. Once — make the pen (on your home PC, stick plugged in)

```bash
cd ~/homelab-agent/pen
python provision.py <USB-path> --base https://homelab.yourdomain.com --name "Travel Pen"
#   e.g.  python provision.py E:\\            (Windows)
#         python provision.py /media/me/USB   (Linux/macOS)
#   add --wipe to erase the stick first; otherwise your other files are kept.
```

This copies the app to the stick, bundles the crypto so the **first run works offline**, writes a
`Start Homelab Pen.bat` launcher, and pre-seeds the agent address so setup only asks for a password.

## 2. Once — enrol the pen

Open the stick and start it:
* **Windows:** double-click **`Start Homelab Pen.bat`** (or `homelab-pen/run.bat`)
* **Linux/macOS:** `homelab-pen/run.sh`

A page opens in your browser. The agent address is filled in. Enter:
* the **five pairing words** from `./pair.sh`,
* a name, and
* **one password** (memorise it — it's the same one you set on the agent).

Press **Enrol** and **approve** on your watch/phone. Done — this is one-time per stick.

## 3. Any time — on a borrowed PC

1. Plug in the stick, start it (step 2's launcher). Nothing is installed on that PC.
2. Pick a level — **View / Files / Terminal** — type your **one password**, and **approve** on your
   watch/phone.
3. Use **Dashboard**, **Files** (download/upload), **Linux VM / RustDesk**, or the **Vault**.
4. **Disconnect / Quit** ends the session and **wipes the temp folder** — nothing is left behind.

> Prefer a text menu instead of the browser page? `run.bat cli` / `./run.sh cli`.

---

## Good to know
* **Three levels:** *View* (dashboard only), *Files* (read/write your shares), *Terminal* (run
  commands — off unless you set `shell = true` on the agent; a separate, powerful permission).
* **Vault:** the pen can also hold your own files **encrypted on the stick**, usable with no network
  (use the pen as a normal, private USB).
* **Nothing hidden:** no persistence, no background processes, no log tampering. The only privacy goal
  is to not leave *your* data on a computer you borrowed.
* **If a connect is refused:** check the agent is running, the address is reachable from that PC, the
  password matches the agent's, and that you approved on the watch/phone within the time limit.
