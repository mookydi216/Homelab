"""Run on a console, as root, from the folder with ./qp. Changes things for a moment, puts them back, and checks that it did.
Leaves alone: Wi-Fi connection, Bluetooth pairing, a running game, sleep."""
import glob, json, os, re, subprocess as sp, time
R = "/home/ark/.config/retroarch/"
def qp(*a): return json.loads(sp.run(["./qp", *a], capture_output=True, text=True, timeout=60).stdout)
def raw(): return re.findall(r"(?:Front Left|Mono): (\d+)", sp.run(["amixer", "sget", hw["volume"]], capture_output=True, text=True).stdout)[0]
bad = 0
def check(name, good, note=""):
    global bad
    bad += not good; print("ok  " if good else "FAIL", name, note, flush=True)
hw = qp("hw")
b0 = open(hw["backlight"] + "/brightness").read().strip()
try: check("brightness 40", qp("brightness", "40")["percent"] == 40); check("brightness +10", qp("brightness", "+10")["percent"] == 50); check("brightness never black", qp("brightness", "0")["percent"] >= 1)
finally: open(hw["backlight"] + "/brightness", "w").write(b0)
check("brightness back", open(hw["backlight"] + "/brightness").read().strip() == b0, b0)
v0 = raw()
try: v = qp("volume", "30")["percent"]; check("volume 30", abs(v - 30) <= 2, v); qp("mute"); check("mute", raw() == "0"); qp("mute"); check("unmute", abs(qp("volume")["percent"] - v) <= 1)
finally: sp.run(["amixer", "-q", "sset", hw["volume"], v0])
check("volume back", raw() == v0, v0)
o = qp("output")
if o["ok"]:
    other = next(c for c in o["choices"] if c not in (o["now"], "OFF"))
    try: check("output " + other, qp("output", other)["now"] == other)
    finally: qp("output", o["now"])
    check("output back", qp("output")["now"] == o["now"], o["now"])
def power(): return [(p["part"], p["governor"], p["min"], p["steps"]) for p in qp("power")["parts"]]
p0 = power()
try:
    for m in ("saver", "balanced", "full"):
        r = qp("power", m); time.sleep(.4); r = qp("power"); check("power " + m, r["mode"] == m, [(p["part"], p["governor"], p["now"], p["max"]) for p in r["parts"]])
        for p in r["parts"]:
            if m == "saver": check("  %s lowest" % p["part"], p["now"] == p["steps"][0] == p["max"])
finally: qp("power", "restore")
check("power back", power() == p0 and not glob.glob("/dev/shm/quickpanel*"), power())
s = qp("shader", "list"); one = s["systems"][0]; f = f"{R}config/{one['core']}/{one['system']}.glslp"; was = open(f, "rb").read(); st = os.stat(f)
try:
    new = next(x for x in s["shaders"] if x != one["shader"])
    check("shader set", qp("shader", "set", one["core"], one["system"], new)["ok"] and new in open(f).read() and os.stat(f).st_uid == st.st_uid, open(f).read().strip())
    check("shader off", qp("shader", "set", one["core"], one["system"], "off")["ok"] and not os.path.exists(f))
    check("shader refuses paths", not qp("shader", "set", "../x", "y", new)["ok"] and not qp("shader", "set", one["core"], one["system"], "../../x")["ok"])
    qp("shader", "set", one["core"], one["system"], one["shader"]); check("shader file same as Dave's", open(f, "rb").read() == was)
finally:
    open(f, "wb").write(was); os.chown(f, st.st_uid, st.st_gid); os.chmod(f, st.st_mode & 0o777)
check("shader back", open(f, "rb").read() == was and qp("shader", "list") == s)
check("game commands refuse without a game", not qp("game", "save")["ok"])
print("FAILED" if bad else "all good", bad)
