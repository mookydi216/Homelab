"""Send-anything inbox (owner 2026-12-07: "let me send a bunch of different stuff like links to Twitter, YouTube, notes,
ideas and etc and the assistant sorts and stores them by itself in notes, diary and etc").

`classify(text)` decides where one thing goes (pure, tested in test_capture.py); routes_capture.py files it:
  youtube  -> Watch later (a note) + a download job          page     -> Saved pages (read later), else a "Links" note
  todo     -> Reminders                                      idea     -> Ideas
  diary    -> today's diary note ("Diary 2026-12-07")        note     -> the "Inbox" note
Dates anywhere in it also go on the calendar (routes_life.scan_dates_in).
"""

from __future__ import annotations

import re

URL = re.compile(r"https?://\S+", re.I)
YT = re.compile(r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch|shorts|live)|youtu\.be/)\S*", re.I)
TODO = re.compile(r"^\s*(?:todo|to do|to-do|task|remind me|reminder|don'?t forget|need to|have to|must|buy|call|pay|book|send|lembrar|comprar)\b[:\s]", re.I)
IDEA = re.compile(r"^\s*(?:idea|ideia|what if|i could (?:make|build)|maybe (?:make|build|add)|app idea|feature idea|project idea)\b", re.I)
DIARY = re.compile(r"^\s*(?:diary|dear diary|di[aá]rio|today i|this morning i|tonight i|i felt|i feel|i went|i met|i finished)\b", re.I)
NOTE = re.compile(r"^\s*(?:note|nota|remember|lembrete)\s*[:\-]", re.I)
PREFIX = re.compile(r"^\s*(?:todo|to do|to-do|task|idea|ideia|diary|dear diary|di[aá]rio|note|nota)\s*[:\-]\s*", re.I)


def classify(text: str) -> tuple[str, str]:
    """-> (where, cleaned text). where: youtube | page | todo | idea | diary | note (note = "not sure": ask the AI)."""
    t = str(text or "").strip()
    if YT.search(t):
        return "youtube", YT.search(t).group(0)
    if URL.fullmatch(t) or (URL.search(t) and len(URL.sub("", t).strip()) < 40):
        return "page", URL.search(t).group(0)
    if NOTE.match(t):
        return "note!", PREFIX.sub("", t, count=1).strip() or t
    for kind, rx in (("todo", TODO), ("idea", IDEA), ("diary", DIARY)):
        if rx.match(t):
            return kind, PREFIX.sub("", t, count=1).strip() or t
    return "note", t


AI_PROMPT = ("Sort this message the owner sent to their own inbox into exactly one word: todo (something to do), idea "
             "(an idea for later), diary (about their day or feelings), or note (anything else to keep).\n\nMessage: ")


def ai_word(answer: str) -> str:
    w = re.findall(r"[a-z]+", str(answer or "").lower())
    return next((x for x in w if x in ("todo", "idea", "diary", "note")), "note")
