"""Homelab extras: the small, declarative add-ons the phone app's Extras store installs (2026-12-07, owner: "a mini app
store for extras, new UI themes and etc, easy for other people to build their own").

An extra is ONE JSON file - no code, so anything in the store is safe to try and removes cleanly. Three types:

  theme      colours for light and dark (+ corners, backdrop, glass), used instead of the built-in looks
  looks      a preset of Settings > Look > Look extras switches and the icon style
  shortcuts  a pack of command-bar favourites (names of app pages, e.g. "Transfers", "Anime")

The format is documented, with examples, in docs/EXTRAS.md. Check a file before sharing it:

    python3 extras_format.py check my-theme.json

`validate(obj)` is pure and returns (errors, warnings); the server, the CLI and the tests all use it.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

FORMAT = "homelab-extra/1"
TYPES = ("theme", "looks", "shortcuts", "addon")
COLOURS = ("bg", "surf", "surf2", "line", "text", "mute", "acc", "acc2", "good", "warn", "bad")
BACKDROPS = ("none", "contours", "grid", "dots", "space", "paper")
SWITCHES = ("holo", "bleed", "coverGlow", "livingEdge", "liquidDock", "bookType", "weatherSky", "realSky",
            "lamp", "cometBars", "touchStars", "bento", "cinematic", "constellations")
ICONS = ("line", "duo", "fill")
TOP_KEYS = {"format", "id", "type", "name", "author", "version", "about", "theme", "looks", "shortcuts", "addon"}
# 2026-12-08 (owner: "make it easy to add extra modules and code bundles to the app, with an app store inside the app for
# things built by other people; make the app and program very modular"): the "addon" type, see docs/EXTRAS.md.
ADDON_KEYS = {"panels", "shortcuts", "service"}
PANEL_KEYS = {"id", "title", "sub", "place", "blocks"}
BLOCK_TYPES = ("text", "kv", "list", "chart", "form", "button")
PLACES = ("library", "settings", "server", "tools")
SERVICE_KEYS = {"run", "files", "about_code"}
RUNNERS = ("python3", "node", "sh")
FILE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
ADDON_MAX_BYTES = 256 * 1024
THEME_KEYS = {"light", "dark", "round", "radius", "backdrop", "glass", "mono"}
MAX_BYTES = 32 * 1024
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _lum(hex_: str) -> float:
    def ch(v: int) -> float:
        c = v / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _text(v: Any, n: int) -> bool:  # noqa: ANN401
    return isinstance(v, str) and 0 < len(v.strip()) <= n


def _palette(name: str, p: Any, dark: bool, errors: list[str], warnings: list[str]) -> None:  # noqa: ANN401
    if not isinstance(p, dict):
        errors.append(f"theme.{name} must be an object of colours")
        return
    for k in COLOURS:
        if not isinstance(p.get(k), str) or not HEX_RE.match(p[k]):
            errors.append(f"theme.{name}.{k} must be a colour like #1A2B3C")
    extra = set(p) - set(COLOURS)
    if extra:
        errors.append(f"theme.{name} has unknown keys: {', '.join(sorted(extra))}")
    if any(e.startswith(f"theme.{name}.") for e in errors):
        return
    # readable text is the one rule a theme must keep: WCAG AA for body text, 3:1 for the quieter grey
    for fg, bg, need in (("text", "bg", 4.5), ("text", "surf", 4.5), ("mute", "surf", 3.0), ("acc", "surf", 3.0)):
        c = contrast(p[fg], p[bg])
        if c < need:
            (errors if fg == "text" else warnings).append(f"theme.{name}: {fg} on {bg} is {c:.1f}:1, needs {need}:1")
    if dark and _lum(p["bg"]) > 0.2:
        warnings.append(f"theme.{name}.bg is quite light for a dark palette")
    if not dark and _lum(p["bg"]) < 0.4:
        warnings.append(f"theme.{name}.bg is quite dark for a light palette")


def validate(obj: Any) -> tuple[list[str], list[str]]:  # noqa: ANN401
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(obj, dict):
        return ["the file must be one JSON object"], []
    limit = ADDON_MAX_BYTES if obj.get("type") == "addon" else MAX_BYTES
    if len(json.dumps(obj)) > limit:
        errors.append(f"the file is bigger than {limit // 1024} KB")
    if obj.get("format") != FORMAT:
        errors.append(f'"format" must be "{FORMAT}"')
    if not isinstance(obj.get("id"), str) or not ID_RE.match(obj["id"]):
        errors.append('"id" must be 3-40 characters: lower-case letters, digits and dashes (e.g. "tide-pool")')
    typ = obj.get("type")
    if typ not in TYPES:
        errors.append(f'"type" must be one of: {", ".join(TYPES)}')
    if not _text(obj.get("name"), 40):
        errors.append('"name" is required (up to 40 characters)')
    for k, n in (("author", 40), ("version", 12), ("about", 160)):
        if k in obj and not _text(obj[k], n):
            errors.append(f'"{k}" must be text up to {n} characters')
    unknown = set(obj) - TOP_KEYS
    if unknown:
        errors.append(f"unknown keys: {', '.join(sorted(unknown))}")
    for other in TYPES:
        if other != typ and other in obj:
            errors.append(f'a "{typ}" extra must not carry "{other}"')

    if typ == "theme":
        t = obj.get("theme")
        if not isinstance(t, dict):
            errors.append('"theme" is required for a theme extra')
        else:
            bad = set(t) - THEME_KEYS
            if bad:
                errors.append(f"theme has unknown keys: {', '.join(sorted(bad))}")
            _palette("light", t.get("light"), False, errors, warnings)
            _palette("dark", t.get("dark"), True, errors, warnings)
            if "round" in t and not isinstance(t["round"], bool):
                errors.append("theme.round must be true or false")
            if "radius" in t and not (isinstance(t["radius"], int) and 0 <= t["radius"] <= 32):
                errors.append("theme.radius must be a whole number 0-32")
            if "backdrop" in t and t["backdrop"] not in BACKDROPS:
                errors.append(f"theme.backdrop must be one of: {', '.join(BACKDROPS)}")
            for k in ("glass", "mono"):
                if k in t and not isinstance(t[k], bool):
                    errors.append(f"theme.{k} must be true or false")
    elif typ == "looks":
        lk = obj.get("looks")
        if not isinstance(lk, dict):
            errors.append('"looks" is required for a looks extra')
        else:
            sw = lk.get("switches", {})
            if not isinstance(sw, dict) or any(k not in SWITCHES or not isinstance(v, bool) for k, v in sw.items()):
                errors.append(f"looks.switches maps these names to true/false: {', '.join(SWITCHES)}")
            if "icons" in lk and lk["icons"] not in ICONS:
                errors.append(f"looks.icons must be one of: {', '.join(ICONS)}")
            if set(lk) - {"switches", "icons"}:
                errors.append("looks only takes \"switches\" and \"icons\"")
    elif typ == "addon":
        _addon(obj.get("id", ""), obj.get("addon"), errors, warnings)
    elif typ == "shortcuts":
        sc = obj.get("shortcuts")
        if not isinstance(sc, list) or not 1 <= len(sc) <= 12 or not all(_text(x, 60) for x in sc):
            errors.append('"shortcuts" is a list of 1-12 page names, e.g. ["Transfers", "Anime"]')
    return errors, warnings


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != "check":
        print("usage: python3 extras_format.py check FILE.json")
        return 2
    try:
        obj = json.loads(open(argv[2], encoding="utf-8").read())
    except (OSError, ValueError) as e:
        print(f"can't read it: {e}")
        return 1
    errors, warnings = validate(obj)
    for w in warnings:
        print("warning:", w)
    for e in errors:
        print("error:", e)
    print("OK - ready to share" if not errors else f"{len(errors)} problem(s) to fix")
    return 1 if errors else 0


def _paths(o: Any) -> list[str]:  # noqa: ANN401
    """Every "path" / "src" string anywhere inside a panel (actions, row actions, block sources)."""
    out: list[str] = []
    if isinstance(o, dict):
        is_action = "label" in o and "type" not in o   # in a block, "path" is where to look inside the answer
        for k, v in o.items():
            if isinstance(v, str) and (k == "src" or (k == "path" and is_action)):
                out.append(v)
            elif not isinstance(v, str):
                out += _paths(v)
    elif isinstance(o, list):
        for v in o:
            out += _paths(v)
    return out


def _addon(xid: str, a: Any, errors: list[str], warnings: list[str]) -> None:  # noqa: ANN401
    """An add-on = server-drawn screens (panels) + optional shortcuts + an optional small program (service).
    Screens may only call the add-on's own routes (/v1/addon/<id>/...), so an add-on can never reach the owner's files,
    keys or other features through the app. The program runs as its own process on 127.0.0.1 and only after the owner
    has read its code and switched it on."""
    if not isinstance(a, dict):
        errors.append('"addon" is required for an addon extra')
        return
    bad = set(a) - ADDON_KEYS
    if bad:
        errors.append(f"addon has unknown keys: {', '.join(sorted(bad))}")
    if not a.get("panels") and not a.get("service"):
        errors.append("an addon needs at least one panel or a service")
    own = f"/v1/addon/{xid}/"
    panels = a.get("panels", [])
    if not isinstance(panels, list) or len(panels) > 8:
        errors.append("addon.panels is a list of up to 8 screens")
        panels = []
    seen = set()
    for i, p in enumerate(panels):
        w = f"addon.panels[{i}]"
        if not isinstance(p, dict):
            errors.append(f"{w} must be an object"); continue
        if set(p) - PANEL_KEYS:
            errors.append(f"{w} has unknown keys: {', '.join(sorted(set(p) - PANEL_KEYS))}")
        if not isinstance(p.get("id"), str) or not ID_RE.match(p["id"]) or p["id"] in seen:
            errors.append(f"{w}.id must be a unique id like \"status\"")
        else:
            seen.add(p["id"])
        if not _text(p.get("title"), 40):
            errors.append(f"{w}.title is required (up to 40 characters)")
        if "place" in p and p["place"] not in PLACES:
            errors.append(f"{w}.place must be one of: {', '.join(PLACES)}")
        blocks = p.get("blocks")
        if not isinstance(blocks, list) or not 1 <= len(blocks) <= 20:
            errors.append(f"{w}.blocks is a list of 1-20 blocks"); continue
        for j, b in enumerate(blocks):
            if not isinstance(b, dict) or b.get("type") not in BLOCK_TYPES:
                errors.append(f"{w}.blocks[{j}].type must be one of: {', '.join(BLOCK_TYPES)}")
        for path in _paths(p):
            if not path.startswith(own) or ".." in path:
                errors.append(f"{w}: \"{path}\" - an add-on's screens may only call {own}...")
    sc = a.get("shortcuts")
    if sc is not None and (not isinstance(sc, list) or len(sc) > 12 or not all(_text(x, 60) for x in sc)):
        errors.append("addon.shortcuts is a list of up to 12 page names")
    sv = a.get("service")
    if sv is not None:
        if not isinstance(sv, dict) or set(sv) - SERVICE_KEYS:
            errors.append(f"addon.service takes: {', '.join(sorted(SERVICE_KEYS))}"); return
        run = sv.get("run")
        files = sv.get("files")
        if not isinstance(files, dict) or not files or not all(FILE_RE.match(k) and isinstance(v, str) for k, v in files.items()):
            errors.append('addon.service.files maps file names (letters, digits, "._-") to their text')
            files = {}
        if not (isinstance(run, list) and 2 <= len(run) <= 6 and all(isinstance(x, str) for x in run) and run[0] in RUNNERS
                and run[1] in files):
            errors.append(f'addon.service.run is like ["python3", "service.py"]: one of {", ".join(RUNNERS)} and one of its files')
        warnings.append("this add-on runs its own program on the server: read its code before switching it on")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
