"""PC test: every plugin's pages against a pretend console and server. Checks they run and print only lines the panel knows."""
import json, os, shutil, subprocess, sys, tempfile  # noqa: E401
from pathlib import Path
H = Path(__file__).resolve().parent
T = Path(tempfile.mkdtemp()); Q = T / "q"; shutil.copytree(H / "plugins", Q / "plugins"); shutil.copytree(H / "store", Q / "store")
for s_ in (H / "store").iterdir(): shutil.copytree(s_, Q / "plugins" / s_.name)  # noqa: E701
R = T / "retro"; R.mkdir()  # noqa: E702
(R / "retro-sync-client.py").write_text(f'''
import sys
src = open({str(H.parent / "pushed/retro-sync-client.py")!r}).read() if __import__("os").path.exists({str(H.parent / "pushed/retro-sync-client.py")!r}) else open({str(H.parent / "retro-sync-client.py")!r}).read()
exec(compile(src.split("\\nif __name__ ==")[0], __file__, "exec"))
SENT = []
def first_working_server(st): return "http://192.168.1.2:8791"
def rom_root(st):
    from pathlib import Path as P
    p = P({str(T)!r}) / "roms"; p.mkdir(exist_ok=True); return p
def ra_setting(k): return "true" if k.endswith("enable") else ""
def _shot_dirs(): return []
def call(st, b, m, path, body=b"", as_device=True):
    print("CALL", m, path, file=sys.stderr)
    g = {{"system": "snes", "rom": "Super Game (USA).sfc", "title": "Super Game, the (USA)", "size": 2500000}}
    p = path.split("?")[0].rsplit("/v1/retro/", 1)[1]
    return {{"queue": {{"items": [{{"system": "gba", "rom": "x/Game.gba"}}]}}, "systems": {{"systems": [{{"id": "snes", "name": "Super Nintendo", "count": 12, "kind": "games"}}]}},
        "games": {{"items": [g], "total": 90}}, "played": {{"items": [{{"game": "snes/Super Game (USA).sfc", "last": 1797990000}}]}}, "saves/list": {{"slots": [{{"slot": "snes/Super Game (USA).srm", "versions": [1, 2]}}]}},
        "saves/versions": {{"versions": [3, {{"version": 2, "ts": 1797000000}}]}}, "notes": {{"notes": {{"snes/Super Game (USA).sfc": {{"text": "Boss:\\nuse ice", "at": 1797990000}}}}}}}}.get(p, {{"ok": True}})
''')
(R / "retro-sync-state.json").write_text(json.dumps({"token": "x", "device_id": "retro-test", "last_sync": 1797990000, "playtime": {"snes/Super Game (USA).sfc": 185.5, "gba/Two.gba": 20}}))
qp = T / "qp"
qp.write_text(f'''#!/usr/bin/python3
import json, sys
on = {str(T / "on")!r}; import os
a = sys.argv[1:]
if a[0] == "playing": print(json.dumps({{"running": True, "retroarch": True, "name": "Super Game (USA)", "core": "snes9x", "core_name": "Snes9x", "system": "snes", "rom": "Super Game (USA).sfc", "config": {str(T / "ra/config")!r}}} if os.path.exists(on) else {{"running": False, "retroarch": False, "name": "", "rom": ""}}))
elif a[0] == "shader": print(json.dumps({{"ok": True, "shaders": ["lcd3x", "crt-easymode"], "systems": [{{"system": "gba", "core": "mGBA", "shader": "lcd3x"}}, {{"system": "snes", "core": "Snes9x", "shader": "crt-easymode"}}]}}))
elif a[0] == "colour": print(json.dumps({{"ok": True, "now": {{"saturation": 50, "contrast": 48}}}}))
else: print(json.dumps({{"ok": True}}))
''')
qp.chmod(0o755)
NEED = {"TITLE": 2, "H": 2, "I": 2, "S": 4, "W": 4, "T": 5, "C": 5, "A": 3, "G": 3, "B": 3, "K": 3, "M": 2, "R": 1, "P": 2, "D": 2, "Z": 2, "PAGE": 1}
bad = pages = 0


def ask(d, *a, value=None):
    e = {**os.environ, "QP": str(qp), "QP_RETRO": str(R), "HOME": str(T)}
    if value is not None: e["QP_VALUE"] = value  # noqa: E701
    p = subprocess.run([sys.executable, str(d / "run"), *a], capture_output=True, text=True, env=e, cwd=d, timeout=60)
    out = [ln.split("\t") for ln in p.stdout.splitlines()]
    w = [ln for ln in out if ln[0] not in NEED or len(ln) < NEED[ln[0]] or any(len(x) > 95 for x in ln[1:2])]
    return p, out, w


def check(d, *a, value=None):
    global bad, pages
    p, out, w = ask(d, *a, value=value); pages += 1  # noqa: E702
    if p.returncode or w or (a[0] == "page" and not out):
        bad += 1; print("BAD", d.name, a, p.returncode, w, p.stderr[-500:])  # noqa: E702
    return out


for run_ in (False, True):
    (T / "on").touch() if run_ else None
    for d in sorted((Q / "plugins").iterdir()):
        if not (d / "about").exists(): continue  # noqa: E701
        seen, todo = set(), [""]
        while todo and len(seen) < 12:
            s = todo.pop(0)
            if s in seen: continue  # noqa: E701
            seen.add(s); out = check(d, "page", s)  # noqa: E702
            todo += [r[1].split("/", 1)[1] for r in out if r[0] == "G" and "/" in r[1]]
            if "-v" in sys.argv and not s: print(f"== {d.name} ({'game' if run_ else 'menu'})", *["  " + " | ".join(r) for r in out[:9]], sep="\n")  # noqa: E701
(T / "on").touch()
P = Q / "plugins"
for d, sub, i, v in ((P / "45-buttons", "", "ab", "1"), (P / "45-buttons", "b:l2", "v:-1", ""), (P / "_homelab", "sys:snes", "get:snes/Super Game (USA).sfc", ""), (P / "10-shaders", "all:hand", "s:lcd3x", ""),
                     (P / "35-screenshots", "", "take", ""), (P / "notes", "", "add", "line two"), (P / "40-backups", "v:snes/Super", "r:2", "")):
    o = check(d, "set", sub, i, v, value=v); print("set", d.name, i, "->", o)  # noqa: E702
f = (T / "ra/config/remaps/Snes9x/Super Game (USA).rmp").read_text(); print(f.replace("\n", " ; "))  # noqa: E702
assert 'btn_a = "0"' in f and 'btn_b = "8"' in f and 'btn_l2 = "-1"' in f
# not connected yet: the page offers it, with the server that `qp page find` saw
(R / "retro-sync-state.json").write_text(json.dumps({"device_id": "retro-test"})); seen_ = T / "server"; os.environ["QP_SERVER"] = str(seen_)  # noqa: E702
o = check(P / "_homelab", "page", ""); assert any(r[:2] == ["K", "pair"] for r in o) and not any("found" in r[2] for r in o if r[0] == "I")  # noqa: E702
seen_.write_text("http://127.0.0.1:9\tTESTPC\n"); o = check(P / "_homelab", "page", ""); print(o)  # noqa: E702
assert ["I", "TESTPC", "Homelab found"] == o[1][:3] and o[2][1] == "app" and o[3][2] == "Connect to it"
o = check(P / "_homelab", "set", "", "pair", "", value="12345678"); assert "did not connect" in o[0][1], o  # noqa: E702
print(pages, "asked,", bad, "bad"); sys.exit(bool(bad))  # noqa: E702
