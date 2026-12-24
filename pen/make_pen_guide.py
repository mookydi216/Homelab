#!/usr/bin/env python3
"""Generate the Homelab Pen user-guide PDF (reportlab Platypus).

    python make_pen_guide.py [output.pdf]

Defaults to ../Homelab-Pen-Guide.pdf (the homelab-watch repo root), matching the watch guide.
"""
import sys
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer,
                                Table, TableStyle, ListFlowable, ListItem, HRFlowable,
                                NextPageTemplate, PageBreak, KeepTogether)

OUT = sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "Homelab-Pen-Guide.pdf")

# ---- palette (matches the Watch guide) --------------------------------------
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
bignum = S("BigNum", fontName="Helvetica-Bold", fontSize=15, leading=17, textColor=LEAF)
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
    # a little "USB stick" motif
    canvas.setFillColor(LEAF)
    canvas.rect(28*mm, A4[1]-66*mm, 40*mm, 12*mm, fill=1, stroke=0)
    canvas.setFillColor(colors.HexColor("#CDE9DF"))
    canvas.rect(68*mm, A4[1]-63.5*mm, 9*mm, 7*mm, fill=1, stroke=0)
    canvas.restoreState()

def chrome(canvas, doc):
    canvas.saveState()
    canvas.setStrokeColor(LINE); canvas.setLineWidth(0.6)
    canvas.line(22*mm, 16*mm, A4[0]-22*mm, 16*mm)
    canvas.setFont("Helvetica", 8); canvas.setFillColor(MUTE)
    canvas.drawString(22*mm, 11*mm, "Homelab Pen — User Guide")
    canvas.drawRightString(A4[0]-22*mm, 11*mm, "Page %d" % doc.page)
    canvas.restoreState()

doc = BaseDocTemplate(OUT, pagesize=A4,
                      leftMargin=22*mm, rightMargin=22*mm, topMargin=20*mm, bottomMargin=20*mm,
                      title="Homelab Pen — User Guide", author="Homelab Watch")
fr = Frame(22*mm, 18*mm, A4[0]-44*mm, A4[1]-38*mm, id="main")
frc = Frame(28*mm, 24*mm, A4[0]-56*mm, 120*mm, id="cover")
doc.addPageTemplates([PageTemplate(id="Cover", frames=[frc], onPage=cover),
                      PageTemplate(id="Main", frames=[fr], onPage=chrome)])

E = []
# ---- cover ----
E += [Spacer(1, 46*mm),
      Paragraph("YOUR HOME SERVER, FROM ANY BORROWED PC", cover_s),
      Spacer(1, 4),
      Paragraph("Homelab Pen", cover_t),
      Spacer(1, 6),
      Paragraph("A USB stick that opens your files, desktop and tools on a computer that isn't "
                "yours — and leaves nothing behind.", cover_s),
      Spacer(1, 10),
      Paragraph("Version 2.0 — October 2026", ParagraphStyle("cv", parent=cover_s, fontSize=10, textColor=colors.HexColor("#8FBDB0")))]
E += [NextPageTemplate("Main"), PageBreak()]

def sec(kick, title):
    return [Paragraph(kick, kicker), Paragraph(title, h1),
            HRFlowable(width="100%", thickness=1.1, color=LINE, spaceBefore=3, spaceAfter=9)]

# ---- 1. What it is ----
E += sec("OVERVIEW", "What the pen is")
E += [Paragraph("The Homelab Pen is a USB stick that lets you use <b>your own</b> home server from a "
    "<b>borrowed</b> computer — remote desktop, your files, and (if you turn it on) a terminal — "
    "<b>without logging into anything or leaving personal data behind</b>.", lead)]
E += bullets([
    "<b>Runs entirely from the stick.</b> It never installs anything on the borrowed PC and never keeps "
    "running after you quit.",
    "<b>Leaves no trace.</b> Everything it writes lives in one app-owned temp folder that is wiped when "
    "you quit (and on Ctrl-C). It never touches existing files, browser history or system logs.",
    "<b>One password + one approval.</b> To connect you need the pen's enrolled key (on the stick), "
    "<b>one password</b>, and a tap on your <b>watch or phone</b>.",
])
E += callout("A lost or stolen stick is useless on its own",
    "The pen's key and token are encrypted under your password, and your home agent only ever trusts the "
    "pen's enrolled key plus a fresh signature on every connection. No password, no phone tap — no access.", "tip")

# ---- 2. Make the pen (one-click) ----
E += sec("PART 1", "Make the pen — the one-click way")
E += [Paragraph("Do this once, on your <b>home PC</b>, with the empty (or spare) USB stick plugged in.", lead)]
E += steps([
    "Open the <b>homelab-watch/pen</b> folder.",
    "Double-click <b>make-pen.bat</b> (Windows) — or run <b>./make-pen.sh</b> (Linux/macOS).",
    "It finds the stick and fills in your agent's address for you. Just confirm, give the pen a name, "
    "and choose whether to wipe the stick (it keeps your other files by default).",
    "Wait a moment while it builds the pen — then it tells you it's done.",
])
E += callout("What it does for you automatically",
    "Detects the USB drive &bull; detects your agent address (a tunnel if you have one, else your home "
    "Wi-Fi) &bull; copies the app &bull; bundles the crypto so the first run works offline &bull; adds a "
    "self-contained Python (Windows) so the borrowed PC needs <i>nothing</i> &bull; writes the "
    "<i>Start Homelab Pen</i> launcher &bull; pre-seeds the address so the pen only ever asks you for a password.", "tip")
E += [Paragraph("Prefer the command line / scripting?", h2),
      Paragraph("The one-click tool is a front-end to <b>provision.py</b>, which takes flags:", body),
      code(["python provision.py E:\\  --name \"Travel Pen\"  --base https://home.example.com",
            "    --wipe        erase the stick first (otherwise your files are kept)",
            "    --no-embed    don't put a self-contained Python on the pen",
            "    --no-wheels   don't bundle the offline crypto wheels"])]

# ---- 3. Enrol once ----
E += sec("PART 2", "Enrol the pen — once")
E += [Paragraph("Still at home, teach the pen and your agent about each other. One time per stick.", lead)]
E += [Paragraph("On the agent PC, get the pairing words", h2),
      Paragraph("Run <b>pair.bat</b> in the agent folder (or <i>agent.py pair</i>). It prints "
                "<b>five words</b>, good for 10 minutes. Also set the home password once:", body),
      code(["agent.py password          set THE password (use the same one on the pen)",
            "pair.bat                   prints the five pairing words"])]
E += [Paragraph("On the pen", h2)]
E += steps([
    "Open the stick and run <b>Start Homelab Pen.bat</b> (Windows) or <b>homelab-pen/run.sh</b>.",
    "A page opens in your browser — the agent address is already filled in.",
    "Enter the <b>five pairing words</b>, a name, and <b>one password</b> (the same one you set on the agent).",
    "Press <b>Enrol</b>, then <b>approve</b> on your watch or phone.",
])
E += callout("Only a manager phone or watch can approve",
    "The pen can never approve itself (nor can the web UI or desktop app). Once you have made your phone/watch "
    "a manager (phone app &rarr; Manager &rarr; Devices &rarr; Make manager), only those devices can approve. "
    "When paired, the pen receives its <b>own key</b>, which can reach only the connect ceremony and, after an "
    "approved connect, the dashboard, files and terminal. A pen enrolled before October 2026 must be paired again.", "tip")
E += callout("That password is everything",
    "The one password you choose here unlocks the pen <i>and</i> proves your home password to the agent. "
    "Memorise it. There is deliberately no copy of it stored anywhere in the clear.", "warn")

# ---- 4. Everyday use ----
E += sec("PART 3", "Use it on a borrowed PC")
E += steps([
    "Plug the stick into any PC. Open it and run the launcher. <b>Nothing is installed on that PC.</b>",
    "Pick what you need — <b>View</b>, <b>Files</b>, or <b>Terminal</b>.",
    "Type your <b>one password</b> and <b>approve</b> on your watch or phone.",
    "Use the <b>Dashboard</b>, <b>Files</b> (download/upload), the <b>Linux VM / remote desktop</b>, or the <b>Vault</b>.",
    "Click <b>Disconnect / Quit</b> when you're done — it <b>wipes the temp folder</b>; nothing is left behind.",
])
E += bullets([
    "<b>Three levels:</b> <i>View</i> (dashboard only), <i>Files</i> (read/write your shares), "
    "<i>Terminal</i> (run commands — only if you enabled <i>shell = true</i> on the agent; a separate, powerful permission).",
    "Prefer a plain text menu over the browser page? Run <b>run.bat cli</b> (or <b>./run.sh cli</b>).",
])
E += callout("No Python on the borrowed PC? Usually fine.",
    "A pen made on Windows carries its own self-contained Python, so it runs on a PC with nothing installed. "
    "If yours was made without it, the pen builds a private environment from the host's Python on first run, "
    "or tells you how to add the self-contained one.", "tip")

# ---- 5. Vault ----
E += sec("PART 4", "The Vault — your encrypted files")
E += [Paragraph("The pen can also hold <b>your own files encrypted on the stick</b>, usable with no network "
    "at all — a normal, private USB drive that only opens with your password. Add files to the Vault from the "
    "pen's page or the text menu; they're unreadable if the stick is lost.", lead)]

# ---- 6. Away from home ----
E += sec("PART 5", "Reaching your agent away from home")
E += [Paragraph("The pen connects to your home agent over the internet. How it reaches it depends on how "
    "your agent is exposed:", body)]
E += bullets([
    "<b>Permanent tunnel on your own domain (best for a pen).</b> A fixed address like "
    "<i>https://home.yourdomain.com</i> that never changes and needs nothing installed on the borrowed PC.",
    "<b>Free quick tunnel.</b> Works, but the address <b>changes every time the agent restarts</b> — you'd "
    "have to re-seed or type the new one.",
    "<b>Home Wi-Fi only.</b> Great at home, but a borrowed PC elsewhere can't reach it.",
])
E += callout("Tip", "If you travel with the pen, set up the permanent tunnel once. The one-click maker will "
    "offer it as the address to pre-seed whenever it finds one.", "tip")

# ---- 7. Troubleshooting ----
E += sec("PART 6", "Troubleshooting")
tbl = [["Symptom", "Fix"],
    ["The connection is refused",
     "Check the agent is running, the address is reachable from that PC, your password matches the agent's, "
     "and that you approved on the watch/phone within the time limit."],
    ["\"only a manager phone or watch can approve\"",
     "Approve from a phone/watch that is a manager (phone app → Manager → Devices → Make manager)."],
    ["\"No Python and no bundled runtime\"",
     "Make the pen on a Windows PC with internet so it carries its own Python, or install Python 3.11+ from "
     "python.org (tick 'Add to PATH'), then run the launcher again."],
    ["The address stopped working away from home",
     "You're probably on a free quick tunnel whose address changed on restart. Re-seed it (make-pen again) or "
     "type the new address; a permanent tunnel avoids this."],
    ["It asks for pairing words again",
     "The enrolment didn't complete, or the stick was re-made. Run pair.bat on the agent for fresh words and "
     "enrol once more."],
    ["Nothing happens when I double-click the maker",
     "Run make-pen.bat from the pen folder on your home PC (not from the stick); it needs the agent's Python "
     "or a Python on PATH."]]
t = Table([[Paragraph(c, callb) for c in r] if i else r for i, r in enumerate(tbl)], colWidths=[55*mm, 110*mm])
t.setStyle(TableStyle([
    ("BACKGROUND",(0,0),(-1,0),TEAL),("TEXTCOLOR",(0,0),(-1,0),colors.white),
    ("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,0),9.5),
    ("FONTNAME",(0,1),(-1,-1),"Helvetica"),("FONTSIZE",(0,1),(-1,-1),9.2),
    ("TEXTCOLOR",(0,1),(0,-1),DARK),("FONTNAME",(0,1),(0,-1),"Helvetica-Bold"),
    ("TEXTCOLOR",(1,1),(1,-1),INK),
    ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white, colors.HexColor("#F4F7F6")]),
    ("LINEBELOW",(0,0),(-1,-1),0.5,LINE),("BOX",(0,0),(-1,-1),0.6,LINE),
    ("VALIGN",(0,0),(-1,-1),"TOP"),
    ("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7),
    ("LEFTPADDING",(0,0),(-1,-1),9),("RIGHTPADDING",(0,0),(-1,-1),9)]))
E += [t, Spacer(1, 10)]

# ---- reference ----
E += sec("REFERENCE", "At a glance")
rows = [
    ("Make a pen (easy)", "double-click  pen\\make-pen.bat"),
    ("Make a pen (Linux/macOS)", "./make-pen.sh"),
    ("Make a pen (scripted)", "python provision.py <USB>  --name  --base  [--wipe]"),
    ("Start the pen", "Start Homelab Pen.bat   (or homelab-pen/run.sh)"),
    ("Text menu instead of browser", "run.bat cli   /   ./run.sh cli"),
    ("Pairing words (on the agent)", "pair.bat   /   agent.py pair"),
    ("Set the home password", "agent.py password"),
    ("What's on the pen", "homelab-pen/ : the app, your Vault, the launcher"),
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
E += callout("Privacy by design", "The pen exists to keep <i>your</i> data off a computer you borrowed — "
    "no persistence, no background processes, no log tampering. It only writes to the one stick you confirm, "
    "and wipes its own temp folder every time you quit.", "tip")

def flatten(seq):
    out = []
    for x in seq:
        out.extend(flatten(x)) if isinstance(x, list) else out.append(x)
    return out

doc.build(flatten(E))
print(f"WROTE {OUT}")
