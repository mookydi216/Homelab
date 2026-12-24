#!/usr/bin/env python3
"""Looks for drawing mistakes in the phone app that compile and pass the tests but look wrong on the phone.

usage: ui_check.py [folder with .kt files]      ends with 1 when something was found
A line that is right as it is gets a comment that says why:  // solid: …   // cut: …   // ink: …   // small: …"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "phone/app/src/main/java/dev/homelab/phone"
PALETTE = r"(?:p|P|pl|OP|Pal|ThemeState\.palette)"
# full-screen pages, readers and players paint their own ground
OWN_GROUND = {"Theme.kt", "Reader.kt", "MangaReader.kt", "Terminal.kt", "AstroAr.kt", "AstroScreen.kt", "CameraScreen.kt", "PdfSign.kt"}


def call_at(text, start):
    """The text of the call whose opening bracket is at or after start, brackets included."""
    i = text.index("(", start)
    depth, quote = 0, False
    for k in range(i, len(text)):
        c = text[k]
        if c == '"' and text[k - 1] != "\\":
            quote = not quote
        if quote:
            continue
        depth += (c == "(") - (c == ")")
        if depth == 0:
            return text[start:k + 1]
    return text[start:]


def find(name, text):
    """(line, kind, what) for every mistake in one file."""
    out = []
    lines = text.split("\n")

    def add(pos, kind, what):
        n = text.count("\n", 0, pos)
        near = lines[n] + (lines[n - 1] if n and lines[n - 1].strip().startswith("//") else "")
        if f"// {kind}:" not in near and not lines[n].strip().startswith(("//", "*")):
            out.append((n + 1, kind, what))

    if name not in OWN_GROUND:
        for m in re.finditer(rf"background\((?:if \([^\n]*?\) [\w.]+ else )?{PALETTE}\.surf2?\)|\bSurface\([^\n]*color = {PALETTE}\.surf2?,", text):
            add(m.start(), "solid", "a solid box hides the sky: use palette.fill")
        for m in re.finditer(r"background\(Color\(0x(?:FF)?[01][0-9A-Fa-f]{5}\)|background\(Color\.Black\)", text):
            if "fillMaxSize" not in lines[text.count("\n", 0, m.start())]:
                add(m.start(), "ink", "a fixed dark box ignores the chosen look: use the palette")
    for m in re.finditer(r"\.horizontalScroll\(", text):
        if name != "Shell.kt":
            add(m.start(), "cut", "a sideways row is cut off hard at its edge: use sideScroll()")
    for m in re.finditer(r"(?<![\w.])(?:Icon)?Text\(", text):
        call = call_at(text, m.start())
        first = call[call.index("(") + 1:].split(",")[0].strip()
        one_line = re.search(r"maxLines = 1\b", call)
        changes = not re.fullmatch(r'"[^"$]*"', first)          # not a fixed word
        if one_line and changes and "overflow" not in call and "softWrap" not in call:
            add(m.start(), "cut", "a long text is cut in the middle of a letter: add overflow = TextOverflow.Ellipsis")
        size = re.search(r"fontSize = (\d+(?:\.\d+)?)\.sp", call)
        if size and float(size[1]) < 9:
            add(m.start(), "small", f"{size[1]} sp is too small to read")
    # one-line texts inside a sideways row need a limit, or one long title fills the screen
    for m in re.finditer(r"\.(?:sideScroll|horizontalScroll)\(", text):
        block = text[m.start():m.start() + 900]
        t = re.search(r"\bText\(", block)
        if t and re.search(r"\.forEach", block[:t.start()]):
            call = call_at(block, t.start())
            if "maxLines = 1" in call and "widthIn" not in call and ".width(" not in block[:t.end() + len(call)]:
                add(m.start() + t.start(), "cut", "one long text can fill the whole row: add widthIn(max = …)")
    return out


def main():
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE
    total = 0
    for f in sorted(folder.rglob("*.kt")):
        for n, kind, what in sorted(set(find(f.name, f.read_text(encoding="utf-8")))):
            total += 1
            print(f"{f.name}:{n}: [{kind}] {what}")
    print(f"{total} drawing mistakes" if total else "drawing: ok")
    return bool(total)


if __name__ == "__main__":
    sys.exit(main())
