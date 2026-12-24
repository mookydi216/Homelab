"""Helpers for QuickPanel plugins written in Python. A plugin is a folder with `about` (name<tab>icon<tab>note) and `run`:
    run page SUB            print the page's lines            run set SUB LINE VALUE    a line was used
A plugin can be in any language; the lines are explained in ui.h and in PLUGINS.md."""
import importlib.util, json, os, re, shutil, subprocess, sys, time  # noqa: E401
from pathlib import Path
VERB, SUB, ID = (sys.argv + ["", "", "", ""])[1:4]
VALUE = os.environ.get("QP_VALUE", (sys.argv + [""] * 5)[4])
QP = os.environ.get("QP", "/home/ark/quickpanel/qp")
ROOT = Path(__file__).resolve().parents[2]
CONF = Path("/home/ark/.config/quickpanel/conf")
RETRO = Path(os.environ["QP_RETRO"]) if os.environ.get("QP_RETRO") else next((Path(d) for d in ("/roms/homelab-retro", "/roms2/homelab-retro", "/home/ark/homelab-retro") if (Path(d) / "retro-sync-client.py").exists()), None)


def _t(x): return re.sub(r"[\t\n\r]+", " ", str(x))
def row(kind, *parts): print("\t".join([kind, *map(_t, parts)]))
def title(t): row("TITLE", t)
def head(t): row("H", t)
def info(label, right="", note=""): row("I", label, right, note)
def slider(i, label, value, icon="", note=""): row("S", i, label, int(value), icon, note)
def switch(i, label, on, note=""): row("W", i, label, int(bool(on)), note)
def steps(i, label, index, names, note=""): row("T", i, label, index, ",".join(names), note)
def choice(i, label, index, names, note=""): row("C", i, label, index, ",".join(_t(n).replace(",", " ")[:27] for n in names[:8]), note)
def do(i, label, right="", note=""): row("A", i, label, right, note)
def text(i, label, right="", note=""): row("K", i, label, right, note)
def page(p, label, right="", note=""): row("G", f"{me()}/{p}", label, right, note)
def me(): return "homelab" if Path(sys.argv[0]).resolve().parent.name == "_homelab" else "p:" + Path(sys.argv[0]).resolve().parent.name
def say(m): row("M", m)
def again(): print("R")
def in_game(what): row("D", what)


def run(*a, timeout=20, **k):
    try:
        p = subprocess.run(list(map(str, a)), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=timeout, **k)
        return p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def behind(code, done):
    """Work that takes long goes on by itself; `done` (and the last line it printed) becomes a notification."""
    sh = 'o=$(%s 2>&1); if [ $? = 0 ]; then "$0" note "$1" "$(printf %%s "$o" | tail -n 1 | cut -c1-120)"; else "$0" note "$1: it did not work" "$(printf %%s "$o" | tail -n 1 | cut -c1-120)"; fi' % code
    subprocess.Popen(["sh", "-c", sh, QP, done], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def qp(*a):
    try:
        return json.loads(run(QP, *a)[1].strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {}


def playing():
    """{running, retroarch, name, core, core_name, system, rom} of what is running now."""
    return qp("playing")


def client():
    """The Homelab Retro app's own code: Wi-Fi, server, saves, RetroArch settings are all in there already."""
    if RETRO is None:
        info("Homelab Retro is not installed here", "", "Install it first, then this page works")
        sys.exit(0)
    s = importlib.util.spec_from_file_location("retro_client", str(RETRO / "retro-sync-client.py"))
    m = importlib.util.module_from_spec(s); sys.modules["retro_client"] = m; s.loader.exec_module(m)  # noqa: E702
    return m


def conf(key, none=""):
    try:
        return next((ln.split("=", 1)[1] for ln in CONF.read_text().splitlines() if ln.startswith(key + "=")), none)
    except OSError:
        return none


def conf_set(key, value):
    CONF.parent.mkdir(parents=True, exist_ok=True)
    old = CONF.read_text().splitlines() if CONF.exists() else []
    t = CONF.with_suffix(".tmp"); t.write_text("\n".join([ln for ln in old if ln and not ln.startswith(key + "=")] + [f"{key}={value}"]) + "\n"); os.replace(t, CONF)  # noqa: E702


def cfg_get(f, key):
    try:
        m = re.search(r'^\s*%s\s*=\s*"?([^"\n]*)"?' % re.escape(key), Path(f).read_text(errors="replace"), re.M)
        return m.group(1).strip() if m else ""
    except OSError:
        return ""


def cfg_set(f, key, value):
    f = Path(f); f.parent.mkdir(parents=True, exist_ok=True)  # noqa: E702
    old = f.read_text(errors="replace").splitlines() if f.exists() else []
    out = [ln for ln in old if not re.match(r"\s*%s\s*=" % re.escape(key), ln)]
    if value is not None:
        out.append(f'{key} = "{value}"')
    t = f.with_name(f.name + ".new"); t.write_text("\n".join(out) + "\n"); os.replace(t, f)  # noqa: E702


def hm(minutes):
    m = int(minutes); return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} m"  # noqa: E702


def ago(t):
    d = int(time.time() - float(t or 0)) // 60
    return "never" if not t else "just now" if d < 1 else f"{d} min ago" if d < 60 else f"{d // 60} h ago" if d < 2880 else f"{d // 1440} days ago"
