#!/usr/bin/env python3
"""Generate the Homelab Watch user guide PDF (reportlab Platypus)."""
import os
import sys

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer,
                                Table, TableStyle, ListFlowable, ListItem, HRFlowable,
                                NextPageTemplate, PageBreak, KeepTogether)

# ---- palette ----------------------------------------------------------------
TEAL   = colors.HexColor("#1E6B5C")
DARK   = colors.HexColor("#10302B")
GREEN  = colors.HexColor("#2E8B74")
LEAF   = colors.HexColor("#3DDC84")
AMBER  = colors.HexColor("#B8860B")
INK    = colors.HexColor("#1A1A1A")
MUTE   = colors.HexColor("#5B6660")
CODEBG = colors.HexColor("#F2F5F4")
CODEBD = colors.HexColor("#D5DEDB")
TIPBG  = colors.HexColor("#EAF5F0")
WARNBG = colors.HexColor("#FBF1DD")
LINE   = colors.HexColor("#DCE4E1")

styles = getSampleStyleSheet()
def S(name, **kw):
    styles.add(ParagraphStyle(name, **kw)); return styles[name]

body = S("Body", parent=styles["BodyText"], fontName="Helvetica", fontSize=10.3,
         leading=15, textColor=INK, spaceAfter=7, alignment=TA_LEFT)
lead = S("Lead", parent=body, fontSize=11, leading=16, textColor=MUTE, spaceAfter=10)
h1 = S("H1", fontName="Helvetica-Bold", fontSize=17, leading=21, textColor=TEAL,
       spaceBefore=6, spaceAfter=4, keepWithNext=1)
h2 = S("H2", fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=DARK,
       spaceBefore=12, spaceAfter=3, keepWithNext=1)
kicker = S("Kicker", fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=GREEN,
           spaceAfter=1, tracking=1)
bullet = S("Bul", parent=body, spaceAfter=3, leading=14.5)
codest = S("GCode", fontName="Courier", fontSize=9, leading=13, textColor=colors.HexColor("#0C2A24"))
callh = S("CallH", fontName="Helvetica-Bold", fontSize=9.5, leading=13, textColor=DARK, spaceAfter=2)
callb = S("CallB", parent=body, fontSize=9.6, leading=13.5, spaceAfter=0)
cover_t = S("CoverT", fontName="Helvetica-Bold", fontSize=30, leading=34, textColor=colors.white)
cover_s = S("CoverS", fontName="Helvetica", fontSize=13, leading=18, textColor=colors.HexColor("#CDE9DF"))
reflabel = S("RefL", fontName="Helvetica-Bold", fontSize=9, leading=12, textColor=DARK)
refval = S("RefV", fontName="Courier", fontSize=9, leading=12, textColor=colors.HexColor("#0C2A24"))

def bullets(items, st=bullet):
    return [ListFlowable([ListItem(Paragraph(t, st), leftIndent=6, value="•") for t in items],
                        bulletType="bullet", start="•", leftIndent=14, bulletColor=GREEN,
                        bulletFontSize=9, spaceBefore=1, spaceAfter=6)]

def code(lines):
    txt = "<br/>".join(ln.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") for ln in lines)
    t = Table([[Paragraph(txt, codest)]], colWidths=[165*mm])
    t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),CODEBG),("BOX",(0,0),(-1,-1),0.6,CODEBD),
        ("LEFTPADDING",(0,0),(-1,-1),9),("RIGHTPADDING",(0,0),(-1,-1),9),
        ("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7),
        ("LINEBEFORE",(0,0),(0,-1),2.5,TEAL)]))
    return [KeepTogether([Spacer(1,2), t, Spacer(1,6)])]

def callout(title, body_html, kind="tip"):
    bg, bar = (TIPBG, GREEN) if kind == "tip" else (WARNBG, AMBER)
    inner = [Paragraph(title, callh)] if title else []
    inner.append(Paragraph(body_html, callb))
    t = Table([[inner]], colWidths=[165*mm])
    t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),bg),
        ("LEFTPADDING",(0,0),(-1,-1),11),("RIGHTPADDING",(0,0),(-1,-1),11),
        ("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8),
        ("LINEBEFORE",(0,0),(0,-1),3,bar)]))
    return [KeepTogether([Spacer(1,2), t, Spacer(1,7)])]

def steps(items):
    return [ListFlowable([ListItem(Paragraph(t, bullet), leftIndent=4) for t in items],
                        bulletType="1", leftIndent=16, bulletFontName="Helvetica-Bold",
                        bulletColor=TEAL, spaceBefore=1, spaceAfter=7)]

# ---- page furniture ---------------------------------------------------------
def cover(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(DARK); canvas.rect(0, 0, A4[0], A4[1], fill=1, stroke=0)
    canvas.setFillColor(TEAL); canvas.rect(0, A4[1]-150*mm, A4[0], 150*mm, fill=1, stroke=0)
    canvas.setFillColor(LEAF)
    for i in range(3):
        canvas.rect(28*mm, A4[1]-62*mm - i*9*mm, 26*mm, 5.5*mm, fill=1, stroke=0)
    canvas.restoreState()

def chrome(canvas, doc):
    canvas.saveState()
    canvas.setStrokeColor(LINE); canvas.setLineWidth(0.6)
    canvas.line(22*mm, 16*mm, A4[0]-22*mm, 16*mm)
    canvas.setFont("Helvetica", 8); canvas.setFillColor(MUTE)
    canvas.drawString(22*mm, 11*mm, "Homelab Watch — User Guide")
    canvas.drawRightString(A4[0]-22*mm, 11*mm, "Page %d" % doc.page)
    canvas.restoreState()

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Homelab-Watch-Guide.pdf")
doc = BaseDocTemplate(OUT, pagesize=A4,
                      leftMargin=22*mm, rightMargin=22*mm, topMargin=20*mm, bottomMargin=20*mm,
                      title="Homelab Watch — User Guide", author="Homelab Watch")
fr = Frame(22*mm, 18*mm, A4[0]-44*mm, A4[1]-38*mm, id="main")
frc = Frame(28*mm, 24*mm, A4[0]-56*mm, 120*mm, id="cover")
doc.addPageTemplates([PageTemplate(id="Cover", frames=[frc], onPage=cover),
                      PageTemplate(id="Main", frames=[fr], onPage=chrome)])

E = []
# ---- cover ----
E += [Spacer(1, 42*mm),
      Paragraph("YOUR PRIVATE HOME SERVER, ON YOUR WRIST", cover_s),
      Spacer(1, 4),
      Paragraph("Homelab Watch", cover_t),
      Spacer(1, 6),
      Paragraph("Set-up &amp; everyday guide — server (Windows &amp; Linux), watch, phone, desktop app, web, "
                "cloud &amp; photos, Find My Watch, security.", cover_s),
      Spacer(1, 10),
      Paragraph("Version 2.1 — October 2026", ParagraphStyle("cv", parent=cover_s, fontSize=10, textColor=colors.HexColor("#8FBDB0")))]
E += [NextPageTemplate("Main"), PageBreak()]

def sec(kick, title):
    return [Paragraph(kick, kicker), Paragraph(title, h1),
            HRFlowable(width="100%", thickness=1.1, color=LINE, spaceBefore=3, spaceAfter=9)]

# ---- What this is ----
E += sec("OVERVIEW", "What this is")
E += [Paragraph("Homelab Watch turns your own PC into a small private server (the <b>agent</b>) that you "
    "reach from your <b>watch</b>, <b>phone</b>, <b>computer</b> and <b>browser</b> over an encrypted connection — "
    "at home over Wi-Fi, or anywhere through a secure tunnel. Nothing goes through a third-party cloud; "
    "the PC is the only server.", lead)]
E += [Paragraph("The pieces", h2)]
E += bullets([
    "<b>Agent</b> (on your Windows or Linux PC) — serves everything and relays data between devices.",
    "<b>Watch app</b> (Wear OS) — dashboard, Ask Claude, power, approvals, and <b>Find My Watch</b> sharing.",
    "<b>Phone app</b> — the full dashboard, approvals, <b>cloud</b> files, <b>auto-sync</b> of photos, "
    "<b>gallery</b> + editor, the watch map, and the Manager screens.",
    "<b>Watch Finder</b> — a tiny stand-alone phone app that shows <i>only</i> the watch on a map.",
    "<b>Desktop app</b> (Windows / Linux) — the phone app for your computer, plus folder sync, SSH, remote desktop and Moonlight.",
    "<b>Web UI</b> — sign in from any browser over the tunnel to control the PC and chat with Claude.",
    "<b>Pen</b> — a USB stick that reaches your PC from a borrowed computer (own guide: Homelab-Pen-Guide.pdf).",
])
E += callout("Good to know", "Every request between a device and the agent is end-to-end encrypted with a "
    "key derived from the pairing — the secret token itself never travels over the network. The web UI, "
    "desktop app and pen can only be used after you press <b>Approve</b> on a manager phone or watch.", "tip")
E += [Paragraph("Five looks", h2),
      Paragraph("Every app has the same five looks: <b>Basic</b>, <b>Forest</b>, <b>Sand</b>, <b>Tactical</b> and "
        "<b>High-tech</b>. Phone: Settings &rarr; Look. Watch: Settings &rarr; the <i>Look</i> chip. Web UI, desktop "
        "app and pen: the <b>Look</b> button at the bottom-right.", body)]

# ---- 1. Set up the server ----
E += sec("PART 1", "Set up the server (the agent)")
E += [Paragraph("Windows", h2),
      Paragraph("Double-click <b>Setup Homelab Server.bat</b> (or run <b>install-windows.ps1</b> in an "
        "Administrator PowerShell). It installs Python, the agent (in C:\\ProgramData\\HomelabAgent) as a startup "
        "task, cloudflared, smartmontools, Sunshine, Wake-on-LAN and a private-network firewall rule.", body),
      Paragraph("Linux (Ubuntu / Debian)", h2),
      Paragraph("From the agent folder, as your normal user (it uses sudo where needed):", body),
      code(["./install.sh            (or: python3 setup-server.py for the guided wizard)"]),
      Paragraph("It installs the agent as the <b>homelab-agent</b> systemd service, cloudflared, smartmontools, "
        "Wake-on-LAN, a LAN-only firewall rule (ufw) and a narrow sudoers rule (power, SMART reads, your listed "
        "services, SSH set-up).", body),
      Paragraph("Both installers ask the same questions (on a fresh install)", h2)]
E += bullets([
    "<b>Away from home</b>: Wi-Fi only, your own domain (Cloudflare named tunnel), Tailscale, or the free quick tunnel.",
    "<b>Optional features</b>: web UI password, Ask Claude (local Claude Code or a bridge), Steam, backup folders "
    "to watch, buttons that run a command.",
    "A <b>home password</b> for the pen (optional), then the <b>master control code</b> — write it down.",
    "<b>Your cloud account</b> (offered when there is none yet): a name, a password and an optional storage "
    "limit. On the phone: Cloud &rarr; Sign in &rarr; that name.",
    "Five <b>pairing words</b> to add each device.",
])
E += callout("Running the installer again",
    "Re-running an installer repairs and updates the agent and <b>keeps</b> your settings, passwords, accounts "
    "and master code. It asks only two things: change how you reach this PC away from home, and make a "
    "<b>new</b> master control code (say no to keep the current one). Add <i>-Features</i> (Windows) or "
    "<i>--features</i> (Linux) to answer the optional-feature questions again.", "tip")
E += [Paragraph("It starts by itself — after a restart too", h2)]
E += bullets([
    "<b>Windows</b>: the <b>Homelab Agent</b> scheduled task runs <i>python.exe agent.py --log agent.log</i> as SYSTEM "
    "at every boot, before anyone logs in. A <b>watchdog</b> in the same task checks every 5 minutes and starts the "
    "agent again if it ever stopped (crash, killed). It runs at normal priority, one copy only.",
    "<b>Linux</b>: the <b>homelab-agent</b> systemd service starts at boot and is restarted whenever it stops.",
    "If the installer says the agent didn't answer, it prints the last lines of its log — they say why.",
])
E += [Paragraph("Updating the server to a new version", h2)]
E += bullets([
    "<b>On the PC</b>: unzip the new release, open its <b>agent</b> folder and double-click <b>update.bat</b> "
    "(Linux: <i>./update.sh</i>). Nothing is asked.",
    "<b>From the phone</b> (managers): Command &rarr; Manager &rarr; <b>App updates</b> &rarr; Server &rarr; "
    "<b>Choose the release zip…</b> (the homelab-&lt;version&gt;.zip from GitHub).",
    "Your settings, passwords, accounts, pairing and files stay. Only the program changes; the old one is kept "
    "in a backup-&lt;version&gt; folder.",
    "If the new version doesn't start, the old one is put back and started again by itself.",
])
E += [Paragraph("The server menu — no typing", h2),
      Paragraph("Windows: Start menu &rarr; <b>Homelab Server Menu</b> (homelab.bat). Linux / macOS: <i>./homelab.sh</i> "
                "in the agent folder. Pick a number; it runs the command and comes back. On Windows only the items "
                "that change the server ask for Administrator.", body),
      code([" 1) Show pairing words (pair a phone/watch)    7) New master control code",
            " 2) Status (is the server running?)            8) Tunnel / away-from-home address",
            " 3) Restart the server                         9) Unblock a device",
            " 4) Accounts (add / change / delete)          10) SSH on/off and keys",
            " 5) Update the server                         11) Show the log",
            " 6) Change passwords                          12) Uninstall",
            "                                               0) Quit"])]
E += [Paragraph("Everyday server commands", h2),
      Paragraph("<i>agent.py help</i> lists every command. Older names (master reset, profile, publish, thaw...) still work.", body)]
E += [Paragraph("Windows (Administrator, in C:\\ProgramData\\HomelabAgent):", body),
      code(["restart.bat          (or Start menu: Restart Homelab Server) - restart the agent",
            "account.bat          (or Start menu: Add Homelab Account)    - add / change accounts",
            "venv\\Scripts\\python.exe agent.py status           (is it answering?)",
            "venv\\Scripts\\python.exe agent.py restart          (same as restart.bat)",
            "venv\\Scripts\\python.exe agent.py pair             (five pairing words)",
            "venv\\Scripts\\python.exe agent.py master-code new  (new master code, works at once)",
            "venv\\Scripts\\python.exe agent.py tunnel           (change the away-from-home address)",
            "type tunnel-url.txt                               (current quick-tunnel address)"]),
      Paragraph("Linux (in the agent folder):", body),
      code(["./restart.sh                              (or: sudo systemctl restart homelab-agent)",
            "./account.sh                              (add / change accounts)",
            "~/.venvs/homelab-agent/bin/python agent.py status",
            "journalctl -u homelab-agent -f            (live log)",
            "./pair.sh                                 (five pairing words)",
            "~/.venvs/homelab-agent/bin/python agent.py master-code new",
            "cat tunnel-url.txt"])]
E += callout("Restart the right way",
    "<i>restart.bat</i> / <i>agent.py restart</i> stops the agent — including an old copy still running from an "
    "earlier install — waits until port 8791 is free, starts it and waits until it answers. Prefer it over "
    "<i>schtasks /End</i> + <i>/Run</i>. The phone can do the same: Command &rarr; Power &rarr; <b>Restart agent</b>.", "tip")
E += [Paragraph("Accounts from the command line", h2),
      Paragraph("<i>agent.py accounts</i> (or account.bat / account.sh, or menu item 4) is a guided menu. For scripts:", body),
      code(["agent.py accounts list",
            "agent.py accounts add anna family --quota 50GB    (asks for her password)",
            "agent.py accounts perms anna cloud                (presets: cloud, family, viewer)",
            "agent.py accounts perms anna view cloud media     (or single permissions)",
            "agent.py accounts quota anna 20GB                 (0 = unlimited)",
            "agent.py accounts password anna",
            "agent.py accounts rm anna [--files]               (--files also deletes her cloud)"])]

# ---- 2. Pair devices + managers ----
E += sec("PART 2", "Pair your devices &amp; choose managers")
E += [Paragraph("Do this once per device, on the same Wi-Fi as the PC.", body)]
E += steps([
    "Run <i>agent.py pair</i> (or ./pair.sh) — five words, valid 10 minutes, one use. Already have a manager "
    "phone or watch? <b>Manager &rarr; Pair a device</b> shows fresh words there too.",
    "Watch / phone: <b>+ / Add</b> &rarr; pick your server &rarr; say or type the words.",
    "Desktop app: <b>Servers</b> tab &rarr; <b>Scan</b> &rarr; your server &rarr; type the words.",
])
E += [Paragraph("Managers — who may press Approve", h2)]
E += bullets([
    "Only a <b>phone or watch</b> can approve a web sign-in, a desktop-app launch or a pen connect.",
    "Once a manager is set, <b>only manager devices</b> can approve. Phone app &rarr; <b>Manager</b> &rarr; "
    "Devices &rarr; ⋮ &rarr; <b>Make manager</b> (do it for your watch too). The phone becomes one automatically. "
    "A manager watch can do it too: Manager &rarr; tap a device &rarr; <b>Make manager</b> / <b>Remove manager</b>.",
    "Every device gets its <b>own key</b> when paired — phones and watches too (older ones are upgraded on their "
    "next connect). Manager &rarr; Devices &rarr; <b>Revoke its key</b> shuts out one device without touching the others.",
])
E += callout("Away from home?", "Pairing needs home Wi-Fi once. Afterwards the apps use the tunnel automatically "
    "and, back on Wi-Fi, learn a changed tunnel address by themselves. On the watch, Server &rarr; "
    "<b>Connection</b> shows and edits both addresses without forgetting the PC.", "tip")

# ---- 3. Everyday use ----
E += sec("PART 3", "Everyday use")
E += [Paragraph("Watch", h2)]
E += bullets([
    "Open a server for CPU, memory, disks, temperature and alerts; <b>Wake &amp; get ready</b> for Moonlight.",
    "Watch face: add the complications <b>Homelab CPU</b>, <b>Homelab alerts</b> and <b>Homelab servers online</b>. "
    "Tiles: <b>Homelab</b>, <b>Wake PC</b> (on the home Wi-Fi) and <b>Find my phone</b> — the phone rings loudly, even on "
    "silent, until you tap Stop (at once with Push or Instant alerts on the phone, else within 15 minutes).",
    "<b>Ask Claude</b>, Docker, actions, <b>Power</b> (sleep / restart / shut down).",
    "Approval cards (\"Web sign-in · code 1234\", \"Desktop app\", \"Pen\") — check the code, then Approve or Deny.",
])
E += [Paragraph("Phone", h2)]
E += bullets([
    "Bottom bar: <b>Base</b> (all servers, gauges, alerts, sign-in approvals, quick actions), "
    "<b>Locate</b> (the watch on the map: Locate now, Boost, Silence), <b>Cloud</b> (files, gallery, auto-sync) "
    "and <b>Command</b> (power, sections, modules, Manager, connection). With more than one server, pick it "
    "with the chips at the top of each hub.",
    "Command &rarr; Sections opens a server's tabs: Overview, Game, Docker, Apps, System, Network, Actions, "
    "Schedule, Processes, Claude.",
    "<b>Manager</b> (manager device only): devices, lockdown, connections, Drives &amp; mirror, SSH, "
    "<b>Accounts</b>, <b>Terminal</b>, All clouds.",
    "<b>Backups</b> (Manager): plans of folders and the cloud to a USB drive or online storage, keeping the "
    "newest versions; <b>Snapshots</b> &rarr; browse &rarr; <b>Restore</b> brings a file or folder back into an "
    "account's cloud (in \"Restored &lt;date&gt;\"). Needs restic on the PC (the installer offers it).",
    "<b>Albums</b>: Files &rarr; ⋮ on a folder &rarr; <b>Make album…</b>, then <b>People</b> to add other accounts "
    "of this server, view only or able to add photos. Gallery &rarr; <b>Albums</b> shows yours and the ones shared "
    "with you. The photos stay in the owner's cloud and use the owner's storage; only the owner can delete them.",
    "<b>Share links</b>: Files &rarr; ⋮ &rarr; <b>Share link…</b> (or the gallery's Share link…) makes a link for "
    "someone without an account: for 1, 7 or 30 days, with an optional password and download limit, and for a "
    "folder optionally letting them add files. Copy or Send it; Files &rarr; <b>Links</b> lists yours with "
    "Remove, Manager &rarr; <b>Share links</b> everyone's. It needs the tunnel (or a public address).",
    "<b>Alert rules</b> (Manager): when a disk (all, or each one) or the temperature counts as a problem, which "
    "containers to watch, quiet hours, and new alerts by <b>email</b> or <b>Telegram</b> too (Save, then Test). For "
    "Gmail use an app password; for Telegram make a bot with @BotFather and give its token and your chat id.",
    "<b>Alerts with the app closed</b> (Settings): every 15 minutes, Instant (a small connection of its own) or "
    "<b>Push</b> — install <b>ntfy</b> (F-Droid), set its default server to the push address Settings shows "
    "(your server &rarr; /push, Copy button), and alerts and approvals arrive within seconds, without Google.",
    "<b>Reconnect</b> (↻ on Base, the server card, the server screen and Command) drops stale connections and finds "
    "the PC again. The app also does it by itself when you come back to it or the phone changes network.",
    "<b>Restart agent</b> (Command &rarr; Power, or server ⋮) restarts only the Homelab program on the PC, not the PC. "
    "The free quick-tunnel address stays the same (the tunnel runs as its own service).",
    "Server ⋮ &rarr; <b>Edit tunnel address</b>.",
])
E += [Paragraph("Terminal (SSH from the phone)", h2)]
E += steps([
    "Command &rarr; Manager &rarr; <b>Terminal</b>. If the PC's SSH server is off, tap <b>Turn on the SSH server</b>.",
    "Tap <b>Allow this phone</b> once: the phone makes its own key and adds it under SSH keys (switch it off there any time).",
    "Pick or type the <b>PC user name</b> and tap <b>Connect</b>. The first connect remembers the PC's host key; if it "
    "ever changes (SSH reinstalled), the app refuses and offers <b>Forget host key</b>.",
    "It is a full terminal: <i>top</i>, <i>nano</i>, colours and arrow keys work. Typing goes straight to the PC; "
    "the key row has <b>Ctrl</b> (then a letter), Esc, Tab, arrows, Home/End, PgUp/PgDn. <b>Line mode</b> types a "
    "whole line first.",
])
E += bullets([
    "It goes through the app's encrypted channel to the PC's own SSH server, so port 22 is never opened to the "
    "internet and it works away from home too. Manager devices only; up to 4 sessions, closed after 10 idle minutes.",
    "Type a command and tap Send. Chips: Tab, Ctrl-C, Ctrl-D, Ctrl-Z, Esc, and ↑ ↓ for earlier commands.",
    "SSH server on another port? Set <i>ssh_port</i> in config.toml.",
])
E += [Paragraph("Web UI (any browser)", h2)]
E += bullets([
    "Open the tunnel address (https). Plain http from another device on your LAN is refused on purpose.",
    "Type the web password — it is <b>never sent</b>; the browser proves it. Then approve the shown code on "
    "your phone/watch. Nothing is stored in a cookie: closing the tab signs you out.",
    "Tabs: Control, Claude, Files, Notes.",
    "<b>With a cloud account</b> (e.g. on an iPhone): type the account name and its password. A manager "
    "approves it, then you see only that account: Files, Photos (with the editor), Albums and Tiles.",
])

# ---- 4. Cloud + photos ----
E += sec("PART 4", "Private cloud, auto-sync &amp; photos")
E += [Paragraph("Your own quota-limited file store on the PC, with trash + restore. Your password never leaves "
    "the device (it is proven with a challenge, not sent). Deleted files wait in <b>Trash</b> (they still count "
    "towards the limit); <b>Empty trash</b> frees the space. Managers are warned at 80 % and 95 % full.", lead)]
E += [Paragraph("1) Create an account (once per person)", h2),
      Paragraph("Phone &rarr; Command &rarr; Manager &rarr; <b>Accounts</b> (also Cloud &rarr; Accounts) &rarr; <b>New account</b>: "
        "a name, a password, what it may do and a storage limit. Or on the PC:", body),
      code(["agent.py account                         (guided menu; account.bat / account.sh)",
            "agent.py profile add anna --quota 50GB   (asks for a password)"])]
E += bullets([
    "<b>Presets</b>: <b>Cloud</b> (files, gallery, auto-sync), <b>Family</b> (Cloud + press module-tile buttons), "
    "<b>Viewer</b> (only see shared module tiles) — or tick single permissions.",
    "<b>Storage limit</b>: pick a size or type your own; uploads stop at the limit. Change it any time.",
    "Change the password, or <b>Delete</b> the account (its files are kept unless you tick \"Also delete its cloud files\"); "
    "its signed-in devices are signed out.",
])
E += [Paragraph("2) Sign in", h2)]
E += steps([
    "Phone: your server &rarr; <b>Cloud</b> tab &rarr; <b>Sign in</b> &rarr; account name + password "
    "(right after creating an account, the app offers to do this for you).",
    "Desktop app: <b>Cloud</b> tab &rarr; sign in the same way.",
])
E += [Paragraph("Auto-sync (phone)", h2)]
E += bullets([
    "Cloud tab &rarr; <b>Auto-sync</b> &rarr; bind this phone (once, with your account login).",
    "Choose sources: <b>Camera</b>, <b>Screenshots</b>, any extra folders. Options: Wi-Fi only, charging only, "
    "how often, and keep on the phone or free space after 30 / 90 days.",
    "<b>Import from card…</b> copies a camera card (USB reader) into <i>Imports/&lt;date&gt;/</i>, skipping duplicates.",
    "<b>Stop &amp; revoke</b> removes the phone's sync key from the server.",
])
E += [Paragraph("Gallery &amp; editor", h2)]
E += bullets([
    "Cloud tab &rarr; <b>Gallery</b>: newest-first grid (All / Photos / Videos), pinch-zoom viewer, download, delete.",
    "<b>Edit</b> (phone): four tabs with a live preview made on the PC — <b>Adjust</b> (exposure, brightness, contrast, "
    "saturation, warmth, hue, sharpness, blur), <b>Filters</b> (B&amp;W, sepia, vivid, invert, auto), <b>Crop &amp; rotate</b> "
    "(crop, rotate, flip) and <b>Size &amp; save</b> (longest side, file type JPEG / PNG / WebP, quality, remove "
    "location and camera info). Saved as a <b>copy</b>; originals are never changed. Sideways phone photos are stood "
    "up first; HEIC is saved as JPEG.",
    "Crop: drag the box on the picture, or a corner to resize it (a ratio chip keeps its shape). <b>Hold</b> the picture "
    "to see the original. <b>↶ / ↷</b> undo and redo. Size &amp; save &rarr; <b>Presets</b> saves your favourite settings on the phone.",
    "Phone: Cloud &rarr; <b>Photo tools</b> (or Gallery &rarr; <b>Select</b>) &rarr; pick photos &rarr; <b>Stack</b>, "
    "<b>Resize / convert</b> (size, file type, quality, a filter — for many photos at once) or <b>Edit</b>.",
    "<b>Select several</b> (phone: long-press; desktop: <b>Select</b>) &rarr; <b>Download</b> to a folder, <b>Convert</b> "
    "(e.g. HEIC &rarr; JPEG, PNG or WebP — new files beside the originals) or <b>Delete</b>.",
    "<b>Stack</b> 2–32 shots of the same scene into one picture: <b>Median</b> removes people walking through, "
    "<b>Mean</b> cuts noise in low light, <b>Lighten</b> makes star trails. <i>Align</i> lines up hand-held shots first.",
])
E += [Paragraph("Folder sync (desktop app)", h2),
      Paragraph("This PC tab &rarr; add a folder and how often; it uploads new and changed files into "
        "<i>PC/&lt;computer&gt;/&lt;folder&gt;</i> in your cloud (resumable, in the background).", body)]

# ---- 5. Find My Watch ----
E += sec("PART 5", "Find My Watch")
E += [Paragraph("The watch shares its position and battery to the agent; any paired phone — or the Watch Finder "
    "app — shows it on a topographic map. It is built to sip battery and data.", lead)]
E += [Paragraph("Turn it on (watch)", h2)]
E += steps([
    "Open a server &rarr; <b>Find my watch</b>.",
    "Switch on <b>Share location</b> and allow location (\"Allow all the time\" for background sharing).",
    "Pick an update rate and the distance threshold.",
])
E += [Paragraph("Find it (phone, Watch Finder or desktop app)", h2)]
E += bullets([
    "<b>📍 Locate now</b> — the watch answers within seconds with one high-accuracy fix.",
    "<b>⚡ Follow 2 min</b> — fast updates for two minutes.",
    "<b>Silence / Resume</b>, update-rate chips, exact coordinates with <b>Copy</b> and <b>Open in Google Maps</b>.",
])
E += [Paragraph("How it saves battery &amp; data", h2)]
E += bullets([
    "A fix at most once per interval; a new position is only sent if the watch moved more than ~20 m — "
    "otherwise a few-byte battery heartbeat. Between reports the watch waits for a \"locate now\" request.",
    "While the watch lies still (its motion sensor hasn't fired) the GPS stays off and only heartbeats go out. "
    "At 20 % battery the reports come half as often; at 10 % only heartbeats — unless you press Locate now "
    "or boost, which always get a fresh fix.",
    "Settings are <b>shared</b>; several phones can watch at once.",
])
E += callout("Watch connected to the phone?", "Then Wear OS sends the watch's traffic through the phone and "
    "usually keeps the watch's Wi-Fi off, so the position goes out over the <b>tunnel</b>. With \"Wi-Fi only\" "
    "(no tunnel) the watch turns its Wi-Fi on just for each report while home Wi-Fi is in range (\"via Wi-Fi\").", "warn")
E += callout("The watch warns you when you're being viewed",
    "Whenever a phone opens the map, the watch shows a warning banner and buzzes.", "warn")
E += callout("Watch Finder is location-only", "The Finder app gets a key that can only read the watch's "
    "location — it cannot see or control anything else on the PC (enforced by the server).", "tip")

# ---- 6. Desktop app ----
E += sec("PART 6", "Desktop app (Windows &amp; Linux)")
E += [Paragraph("Copy the <b>desktop</b> folder to the computer and start it:", body),
      code(["Windows:  double-click run.bat", "Linux:    ./run.sh      (needs python3-venv; Chrome/Chromium/Edge for an app window)"]),
      Paragraph("First run makes a small private Python environment, then opens the app window. Pair it in "
        "<b>Servers</b>. Each launch shows a lock screen with a code — approve it on your phone/watch.", body)]
E += bullets([
    "<b>Status</b>: meters, approvals, power, actions, containers. <b>Find watch</b>: the map.",
    "<b>Cloud</b> + <b>Gallery</b>: browse, drag-and-drop upload, download, delete.",
    "<b>This PC</b>: synced folders, <b>SSH</b> (makes a key and registers it; opens a terminal), "
    "<b>Wake</b>, open the web UI, and <b>Remote desktop</b>: <b>RustDesk</b> (works from anywhere, needs RustDesk "
    "on both), <b>RDP</b> (home network) or <b>Moonlight</b> (games).",
    "<b>Servers</b>: with several PCs, <b>Make main</b> picks the one that opens first. "
    "<b>Start with this computer</b> opens the app when you sign in, so folder sync keeps running.",
    "It <b>updates itself</b> from your server (only changed, hash-checked files). A banner offers "
    "<b>Update now</b>, then <b>Restart now</b>; switch it off in Servers.",
])

E += [Paragraph("Module tiles", h2)]
E += bullets([
    "A manager adds <b>modules</b> (phone &rarr; Manager &rarr; 🧩 Modules): a weather station, a camera snapshot, "
    "an alarm, a sensor or a link — each with its address and optional buttons (\"Arm\", \"Open gate\").",
    "<b>Home Assistant</b>: Add &rarr; homeassistant, give its address and a long-lived access token (Home Assistant "
    "&rarr; your profile &rarr; Security), Save, then <b>Entities</b> to pick lights, switches, sensors and scenes. The "
    "tile switches them and runs scenes; the token stays on the PC. Accounts need the Actions permission to switch.",
    "They show as tiles on the phone's Overview, on the watch and in the desktop app's Status tab. The PC fetches "
    "them, so their addresses and keys never reach the devices; pick which accounts see each one.",
])
E += [Paragraph("App updates", h2)]
E += bullets([
    "Put a newer APK on the PC with <i>agent.py publish &lt;apk&gt;</i> (the installer does it for you) — or send it "
    "<b>from a manager phone</b>: Command &rarr; Manager &rarr; <b>App updates</b> &rarr; \"Send this phone's app to "
    "everyone\" or \"Choose an APK file…\". The server only takes a Homelab app that is newer and signed with the same key.",
    "Every phone and watch hears about it at once through its live connection: an <b>\"⬆ Update available\"</b> banner "
    "(Base and Command on the phone, the watch's home list, the top of Watch Finder) and a notification. With automatic "
    "updates on it installs by itself on Wi-Fi; otherwise tap <b>Update</b>. Apps also check every 6 hours.",
    "The first update asks to allow \"install unknown apps\"; on Android 12+ later ones install by themselves.",
])

# ---- 7. Manager & security ----
E += sec("PART 7", "Manager &amp; security")
E += bullets([
    "<b>Lockdown</b> cuts off everyone except the manager; the manager lifts it with the <b>master control code</b>.",
    "<b>Strict security</b> (<i>security_enforce = true</i>) refuses the shared token over the network, so only "
    "devices with their own key get in. The installer offers it (on for a fresh install). Phone/watch apps "
    "<b>version 1</b> can't connect while it's on — install the new apps and pair again first.",
    "The phone's Manager lists every device that has talked to the PC (Wi-Fi or tunnel, last seen) and can remove them.",
])
E += callout("If you ever get stuck", "On the PC itself you can always recover: "
    "<i>agent.py lockdown lift</i>, or <i>agent.py master reset</i> for a new code (it works at once).", "tip")
E += [Paragraph("SSH — several people, each with their own key", h2)]
E += bullets([
    "Phone &rarr; Manager &rarr; <b>SSH</b>: install/start the SSH server, add / disable / remove keys.",
    "Or on the PC: <i>agent.py ssh enable</i>, <i>agent.py ssh add &lt;name&gt; &lt;public-key&gt;</i>, <i>agent.py ssh status</i>.",
    "Works on Windows (OpenSSH Server + firewall) and Linux (openssh-server + systemd).",
])
E += callout("Where the key comes from", "The key is made on the device that will log <i>in</i>, not on the server. "
    "On that computer run <i>ssh-keygen -t ed25519</i> (press Enter for the defaults), then show the public half: "
    "<i>type %USERPROFILE%\\.ssh\\id_ed25519.pub</i> on Windows or <i>cat ~/.ssh/id_ed25519.pub</i> on Linux/macOS. "
    "Copy that one line (it starts with <i>ssh-ed25519 AAAA…</i>), send it to your phone, then Manager &rarr; SSH "
    "&rarr; <b>+ Add key</b> &rarr; a name &rarr; <b>Paste from clipboard</b>. Never share the file without "
    "<i>.pub</i> — that is the private key. On a phone, apps like Termux or Termius can make a key the same way. "
    "The desktop app's This PC &rarr; SSH does all of this for you.", "tip")
E += [Paragraph("Two-drive mirror", h2)]
E += bullets([
    "Phone &rarr; Manager &rarr; <b>Drives &amp; mirror</b>: folder pairs copied to both drives, and drive groups — "
    "if one drive starts failing, writes <b>freeze on both</b> and you get an alert.",
    "After replacing the drive press <b>Thaw</b> (or <i>agent.py thaw</i>). Needs a second internal/external drive — "
    "not the pen USB.",
])

# ---- 8. Update / uninstall ----
# ---- 8. New in 2.4 ----
E += sec("PART 8", "Books, Claude, screens, camera &amp; more (2.4)")
E += [Paragraph("Everything below is a separate switch on an account (Manager &rarr; Accounts &rarr; permissions), so you can hand out "
    "just one thing: <b>stream</b>, <b>books</b>, <b>ai</b> / <b>ai_full</b>, <b>screen</b>, <b>vm</b>, <b>browser</b>, <b>camera</b>, "
    "<b>receive</b>, <b>upload</b>, <b>pc</b>, <b>location</b>. The phone opens these web tools inside the app, already signed in: "
    "Command &rarr; the tile for the tool. The web tools need the tunnel address (https).", body)]
tbl2 = [["Feature", "Set it up"],
    ["Books (epub, mobi, azw3, fb2, pdf, cbz, zip, txt; djvu, rar, cbr)",
     "Put your books in a folder and add it to config.toml:  [library]  books = [\"D:/Books\"]  (movies and music work the same). "
     "Restart the agent. Open Books in the phone app (native reader: epub, mobi, azw3, fb2, txt, pdf, cbz) or the web UI. Dark mode turns the pages dark, bookmarks and your place are kept on the server. "
     "djvu needs djvulibre (ddjvu); rar / cbr needs 7-Zip or bsdtar."],
    ["Book search (optional)",
     "Off. Only if you want it: [annas]  enabled = true  mirror = \"https://...\" with a mirror YOU choose. It searches, you paste a direct file "
     "link, and the file is virus-scanned before it is kept."],
    ["Movies and music", "Same [library] folders. Web UI: Media. Phone: Command &rarr; Media. Large video through a Cloudflare tunnel may break "
     "Cloudflare's free terms - on home Wi-Fi the phone connects directly."],
    ["Claude chat",
     "Needs Claude Code logged in on the server (claude = true) or the Claude bridge. An <b>ai</b> account gets plain chat with no tools; "
     "<b>ai_full</b> can use tools, and each tool use waits for a manager to Allow on the phone (Command screen)."],
    ["Antivirus",
     "Nothing to switch on: every file that arrives is scanned and infected ones are deleted. Windows uses Windows Defender (keep it on). "
     "To use ClamAV instead, install it so clamscan or clamdscan is on the PATH, then restart the agent. With no scanner files are still accepted "
     "and the server only warns."],
    ["PC screen (see + control)",
     "Run <i>screen-setup.ps1</i> once as administrator (installs TightVNC for this PC only; Linux: screen-setup.sh with x11vnc). "
     "The script also restarts the agent and checks the screen server (the installer offers this step too). Web UI &rarr; Screens &rarr; PC screen."],
    ["Linux test machine", "Install QEMU, set [vm]  iso = \"C:/isos/debian.iso\" for the first boot, then Screens &rarr; Linux machine &rarr; Start."],
    ["Remote browser", "Linux servers: apt install xvfb x11vnc chromium. On Windows open a browser inside the Linux machine."],
    ["Nikon camera (phone, native)", "Camera menu: Wi-Fi on. On the phone join the camera's Wi-Fi, then Command &rarr; Camera &rarr; Connect: live view, shutter, "
     "autofocus and manual focus, previews, Save to phone, To server, Stack on server. Needs no server setup. Not yet tried on a real D5500."],
    ["Nikon camera (web)", "Optional, from the server: install gphoto2, join the camera's Wi-Fi from the server, set [camera]  ip = \"192.168.1.1\". Web UI &rarr; Camera."],
    ["Quick actions", "Server &rarr; Actions tab &rarr; Add or change actions (manager phones). Each action runs one PowerShell / bash command on the server; "
     "mark it \"Are you sure?\" or \"keeps running\". Actions listed in config.toml are changed there."],
    ["Protection (ad / tracker blocker)", "Phone: Command &rarr; Protection &rarr; switch on. Only name lookups go through the server. "
     "Managers see the numbers and add Always / Never block rules. Lists: [dns]  lists = [...]."],
    ["Receive links, Uploader accounts", "Phone: Cloud &rarr; Share links &rarr; New receive link. Documents, text and pictures arrive after the "
     "virus scan; anything else waits for a manager's Allow (shown with the file name and type)."],
    ["Small separate apps", "Homelab Books and Homelab Claude: same pairing, one tool each. They update from the server like the others."]]
t8 = Table([[Paragraph(c, callb) for c in r] if i else r for i, r in enumerate(tbl2)], colWidths=[48*mm, 117*mm])
t8.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),TEAL),("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,0),9.5),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#F4F7F6")]),
    ("LINEBELOW",(0,0),(-1,-1),0.5,LINE),("BOX",(0,0),(-1,-1),0.6,LINE),("VALIGN",(0,0),(-1,-1),"TOP"),
    ("TOPPADDING",(0,0),(-1,-1),6),("BOTTOMPADDING",(0,0),(-1,-1),6),
    ("LEFTPADDING",(0,0),(-1,-1),8),("RIGHTPADDING",(0,0),(-1,-1),8)]))
E += [t8, Spacer(1, 8)]
E += callout("Not included", "Sending <b>all</b> phone traffic through the server (a full VPN) is not built: a Cloudflare tunnel cannot carry it. "
    "Use WireGuard or Tailscale for that; Protection covers the ad / tracker blocking.", "warn")

# ---- 9. Update / uninstall ----
E += sec("PART 9", "Update, reinstall &amp; uninstall")
E += [Paragraph("Updating = double-click <b>update.bat</b> (Linux: update.sh) in the NEW release's agent folder, or send the release zip from the phone "
      "(Manager &rarr; App updates). Settings, accounts, keys and data are kept, the old files are backed up, and a version that will not start "
      "is rolled back by itself. The release's apps are published to the server so phones update from the app.", body),
      Paragraph("Windows", h2),
      code([".\\uninstall-windows.ps1              stop &amp; remove the agent, keep your data",
            ".\\uninstall-windows.ps1 -Reinstall   clean out, then reinstall (keeps config)",
            ".\\uninstall-windows.ps1 -Purge       also delete the whole data folder"]),
      Paragraph("Linux", h2),
      code(["./uninstall.sh                clean the service + venv, keep your data",
            "./uninstall.sh --reinstall    clean, then run install.sh again",
            "./uninstall.sh --purge        also delete config.toml and data"])]
E += callout("Your data is safe by default", "A plain uninstall keeps config.toml, your cloud files, accounts "
    "and settings — only <b>-Purge / --purge</b> deletes them.", "tip")

# ---- 9. Troubleshooting ----
E += sec("PART 10", "Troubleshooting")
tbl = [["Symptom", "Fix"],
    ["Can't reach the server away from home",
     "The quick-tunnel address changes when the PC restarts (not when only the agent does). Get on home Wi-Fi once so the app learns it, or edit it "
     "(watch: Connection; phone: ⋮ Edit tunnel address). A named tunnel on your own domain never changes."],
    ["\"Unable to resolve host …trycloudflare.com\" on mobile data",
     "Update the phone / Finder app — they fall back to secure DNS (1.1.1.1 / 8.8.8.8) for fresh tunnel names."],
    ["Approve button missing / \"only a manager phone or watch can approve\"",
     "Make that phone/watch a manager (phone app → Manager → Devices → Make manager)."],
    ["Phone/watch can't connect, \"refused\" or stuck on approval after reinstalling the server",
     "Strict security is on and the device runs app version 1. Install the new APKs, then pair again with the words."],
    ["pair.bat says \"Permission denied\"", "Use the agent from this version (pairing no longer needs admin), or run it as Administrator."],
    ["Desktop app stays on the lock screen", "Approve the code on a manager phone/watch; it unlocks for 12 hours."],
    ["Web UI says \"use https\"", "Open the tunnel address (https) instead of the LAN http address."],
    ["Watch not showing on the map",
     "Watch → Find my watch → Share location on, allow Location, check it isn't Silenced. \"has no tunnel\": "
     "the server is set to Wi-Fi only and the watch is away from home Wi-Fi — pick a tunnel (menu item 8 / agent.py tunnel)."],
    ["Agent not answering after a change",
     "agent.py status, then restart.bat (Windows) / ./restart.sh (Linux), or the phone's Restart agent. "
     "Logs: agent.log in the agent folder / journalctl -u homelab-agent."],
    ["Installer says \"Agent slow to start\"",
     "Fixed in 2.2: an old agent copy kept the port. Re-run the installer from this version; it ends the old "
     "copy first and prints the log if the agent still doesn't answer."],
    ["The app stays disconnected after switching apps or networks",
     "Phone: tap Reconnect (↻). Watch: ↻ Refresh. Since 2.2 both reconnect by themselves when you come back to the app."],
    ["Agent gone after the PC restarted",
     "Re-run the installer (it registers the boot + watchdog task). Check: schtasks /Query /TN \"Homelab Agent\"."],
    ["Phone update says \"signatures do not match\"",
     "The app on the phone was signed with another key than the one on the server. Uninstall the app once and install the server's APK "
     "(your pairing is asked again). Keep one signing key from then on."],
    ["Screens says the PC screen server is not running", "Run screen-setup.ps1 as administrator once, then restart the agent."],
    ["Books / Media list is empty", "Set the folders under [library] in config.toml and restart the agent; the service account needs access to them."],
    ["Terminal: \"the PC refused this phone's key\"",
     "Check the PC user name, and that this phone's key is on under Manager → SSH keys."]]
t = Table([[Paragraph(c, callb) for c in r] if i else r for i, r in enumerate(tbl)], colWidths=[52*mm, 113*mm])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),TEAL),("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,0),9.5),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#F4F7F6")]),
    ("LINEBELOW",(0,0),(-1,-1),0.5,LINE),("BOX",(0,0),(-1,-1),0.6,LINE),
    ("VALIGN",(0,0),(-1,-1),"TOP"),
    ("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7),
    ("LEFTPADDING",(0,0),(-1,-1),9),("RIGHTPADDING",(0,0),(-1,-1),9)]))
E += [t, Spacer(1, 10)]

# ---- 10. Reference card ----
E += sec("REFERENCE", "Where your settings live")
rows = [
    ("Home LAN address", "http://<your-pc-ip>:8791"),
    ("Web dashboard password", "set by the installer — change: agent.py passwords, or the phone"),
    ("Master control code", "the one your installer showed — new one: agent.py passwords"),
    ("All passwords", "agent.py passwords (PC)  ·  Manager → Passwords (phone)"),
    ("Agent folder (Windows)", "C:\\ProgramData\\HomelabAgent"),
    ("Agent folder (Linux)", "where you ran install.sh; venv ~/.venvs/homelab-agent"),
    ("Task / service", "Homelab Agent  /  homelab-agent.service"),
    ("Current tunnel", "tunnel-url.txt in the agent folder"),
    ("Restart / check the agent", "restart.bat or ./restart.sh  ·  agent.py status"),
    ("Add an account", "agent.py accounts  (or account.bat / account.sh)"),
    ("Everything else", "Homelab Server Menu (homelab.bat)  ·  ./homelab.sh  ·  agent.py help"),
]
rt = Table([[Paragraph(k, reflabel), Paragraph(v.replace("&","&amp;").replace("<","&lt;"), refval)] for k, v in rows],
           colWidths=[55*mm, 110*mm])
rt.setStyle(TableStyle([
    ("ROWBACKGROUNDS",(0,0),(-1,-1),[colors.HexColor("#F4F7F6"), colors.white]),
    ("BOX",(0,0),(-1,-1),0.6,LINE),("LINEBELOW",(0,0),(-1,-2),0.4,LINE),
    ("VALIGN",(0,0),(-1,-1),"MIDDLE"),
    ("TOPPADDING",(0,0),(-1,-1),6),("BOTTOMPADDING",(0,0),(-1,-1),6),
    ("LEFTPADDING",(0,0),(-1,-1),9),("RIGHTPADDING",(0,0),(-1,-1),9)]))
E += [rt, Spacer(1, 8)]
E += callout("Keep your secrets private", "Write your master code and web password somewhere safe, not in "
    "this guide. Change any password at any time on the PC with <i>agent.py passwords</i> (a menu: web UI, "
    "pen, an account, a new master code), or the web UI and pen passwords from the phone: Command &rarr; "
    "Manager &rarr; <b>Passwords</b>. The old password stops working at once.", "warn")

def flatten(seq):
    out = []
    for x in seq:
        out.extend(flatten(x)) if isinstance(x, list) else out.append(x)
    return out

doc.build(flatten(E))
print(f"WROTE {OUT}")
