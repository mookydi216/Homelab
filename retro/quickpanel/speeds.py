#!/usr/bin/env python3
"""Extra speeds for consoles with the RK3326 chip:   speeds.py add | remove | state      (as root)

The speeds a console can use stand in a startup file on the SD card (the device tree, /boot/*.dtb). "add" puts a few more in:
  processor  the next two steps (1560 and 1608 MHz, or 1416 and 1512 on a console that stops at 1296), marked "turbo": the kernel does not use those until /sys/.../cpufreq/boost is 1
  graphics   600 MHz. There is no such mark for it, so a small service holds it at its normal speed before the menu starts
No voltage goes above what the file has already. The first file stays beside the new one, with a note how to put it back.
Anything that does not look exactly as expected: nothing is changed.
"""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("QP_ROOT", "/"))      # another folder for the tests
BOOT, NOTE = ROOT / "boot", ROOT / "etc/quickpanel-speeds"
UNIT = ROOT / "etc/systemd/system/quickpanel-speeds.service"
CPU_MORE = {1512000000: (1560000000, 1608000000), 1296000000: (1416000000, 1512000000)}
GPU, GPU_MORE = 520000000, 600000000
BEGIN, END, PROP, NOP, STOP = 1, 2, 3, 4, 9
README = "EXTRA SPEEDS - how to undo.txt"


class No(Exception):
    pass


class Tree:
    """A device tree, read just far enough to put nodes in."""

    def __init__(self, data):
        self.data = data
        if len(data) < 40 or struct.unpack(">I", data[:4])[0] != 0xD00DFEED:
            raise No("the startup file is not a device tree")
        (_, self.total, st, ss, rs, self.version, self.last, self.cpu, ssize, tsize) = struct.unpack(">10I", data[:40])
        if self.version != 17 or self.total > len(data):
            raise No("the startup file has another format")
        self.reserved = data[rs:rs + 16 * (1 + next(i for i in range(999) if data[rs + 16 * i:rs + 16 * i + 16] == bytes(16)))]
        self.nodes, self.strings = data[st:st + tsize], data[ss:ss + ssize]
        self.pad = self.total - max(st + tsize, ss + ssize)

    def name(self, at):
        return self.strings[at:self.strings.index(b"\0", at)].decode()

    def walk(self):
        """(path, where the node starts, where its END is, {property: value}) of every node"""
        i, stack, out = 0, [], []
        while True:
            t = struct.unpack_from(">I", self.nodes, i)[0]
            if t == BEGIN:
                e = self.nodes.index(b"\0", i + 4)
                stack.append([self.nodes[i + 4:e].decode(), i, {}])
                i = (e + 4) & ~3
            elif t == END:
                out.append(("/".join(s[0] for s in stack) or "/", stack[-1][1], i, stack[-1][2]))
                stack.pop()
                i += 4
            elif t == PROP:
                n, s = struct.unpack_from(">II", self.nodes, i + 4)
                stack[-1][2][self.name(s)] = self.nodes[i + 12:i + 12 + n]
                i = (i + 12 + n + 3) & ~3
            elif t == NOP:
                i += 4
            elif t == STOP and not stack:
                return out
            else:
                raise No("the startup file could not be read")

    def key(self, name):
        n = name.encode() + b"\0"
        at = (b"\0" + self.strings).find(b"\0" + n)
        if at < 0:
            at = len(self.strings)
            self.strings += n
        return at

    def node(self, name, props):
        b = name.encode() + b"\0"
        o = struct.pack(">I", BEGIN) + b + bytes(-len(b) % 4)
        for k, v in props.items():
            o += struct.pack(">III", PROP, len(v), self.key(k)) + v + bytes(-len(v) % 4)
        return o + struct.pack(">I", END)

    def pack(self):
        rs = 40
        st = rs + len(self.reserved)
        ss = st + len(self.nodes)
        total = (ss + len(self.strings) + self.pad + 3) & ~3
        head = struct.pack(">10I", 0xD00DFEED, total, st, ss, rs, 17, self.last, self.cpu, len(self.strings), len(self.nodes))
        return (head + self.reserved + self.nodes + self.strings).ljust(total, b"\0")


def tables(tree):
    """{"cpu": [(speed, node)], "gpu": ..., "bus": ...} and the nodes of the tables themselves"""
    nodes = tree.walk()
    speeds, own = {}, {}
    for kind, name in (("cpu", "cpu0-opp-table"), ("gpu", "gpu-opp-table"), ("bus", "bus-apll-opp-table")):
        t = [n for n in nodes if n[0] == "/" + name]
        if len(t) != 1:
            raise No("the startup file has no list of speeds that is known here")
        own[kind] = t[0]
        speeds[kind] = sorted((struct.unpack(">Q", n[3]["opp-hz"])[0], n) for n in nodes
                              if n[0].startswith("/" + name + "/") and len(n[3].get("opp-hz", b"")) == 8
                              and n[3].get("status", b"okay\0") in (b"okay\0", b"ok\0"))
    core = next((n for n in nodes if n[0] == "/cpus/cpu@0"), None)
    if not core or core[3].get("operating-points-v2") != own["cpu"][3].get("phandle", own["cpu"][3].get("linux,phandle")):
        raise No("the startup file links its speeds in another way")
    return speeds, own


def more(data):
    """The same startup file with the extra speeds in it."""
    tree = Tree(data)
    if tree.pack()[:tree.total] != data[:tree.total] and Tree(tree.pack()).walk() != tree.walk():
        raise No("the startup file could not be copied exactly")
    speeds, own = tables(tree)
    cpu, gpu, bus = (speeds[k][-1][0] if speeds[k] else 0 for k in ("cpu", "gpu", "bus"))
    if cpu not in CPU_MORE or gpu != GPU or bus < cpu:
        raise No("this console has other speeds than the ones known here")
    new, steps = [], [("cpu", h) for h in CPU_MORE[cpu]] + [("bus", h) for h in CPU_MORE[cpu] if h > bus] + [("gpu", GPU_MORE)]
    for kind, hz in steps:
        props = {k: v for k, v in speeds[kind][-1][1][3].items() if k not in ("phandle", "linux,phandle", "opp-suspend")}
        volt = props["opp-microvolt"]          # the highest of this step: better chips use less there, but not for more speed
        for k in props:
            if k.startswith("opp-microvolt"):
                if len(props[k]) != len(volt) or max(struct.iter_unpack(">I", props[k])) > max(struct.iter_unpack(">I", volt)):
                    raise No("the voltages in the startup file are written in another way")
                props[k] = volt
        props["opp-hz"] = struct.pack(">Q", hz)
        if kind == "cpu":
            props["turbo-mode"] = b""
        new.append((own[kind][2], tree.node(f"opp-{hz}", props)))
    for at, b in sorted(new, key=lambda x: -x[0]):       # from the end, so the earlier places stay right; equal places keep any order
        tree.nodes = tree.nodes[:at] + b + tree.nodes[at:]
    out = tree.pack()
    check(data, out, {f"{own[k][0]}/opp-{h}" for k, h in steps})
    return out


def check(old, new, want):
    """Reads the new file again: everything from the old one is there, and only the extra steps are new."""
    a = {n[0]: n[3] for n in Tree(old).walk()}
    b = {n[0]: n[3] for n in Tree(new).walk()}
    if set(b) - set(a) != want or any(b.get(k) != v for k, v in a.items()):
        raise No("the new startup file did not come out right")
    for n in want:
        top = max(struct.iter_unpack(">I", b[n]["opp-microvolt"]))
        table = n.rsplit("/", 1)[0]
        if top > max(max(struct.iter_unpack(">I", v)) for p, d in a.items() if p.startswith(table + "/") for k, v in d.items() if k == "opp-microvolt"):
            raise No("a voltage would be too high")


def running():
    """What the kernel uses now, to be sure of the right file: (name of the console, processor speeds in Hz)"""
    d = ROOT / "proc/device-tree"
    try:
        speeds = sorted(struct.unpack(">Q", f.read_bytes())[0] for f in (d / "cpu0-opp-table").glob("*/opp-hz"))
        return (d / "model").read_bytes(), (d / "compatible").read_bytes(), speeds
    except (OSError, struct.error):
        raise No("this console does not say which startup file it uses") from None


def startup_file():
    model, fits, speeds = running()
    if b"rockchip,rk3326" not in fits.split(b"\0"):
        raise No("extra speeds are only known for the RK3326 chip")
    text = ""
    for f in (BOOT / "boot.ini", BOOT / "extlinux/extlinux.conf"):
        if f.is_file():
            text = "\n".join(line for line in f.read_text(errors="replace").splitlines() if not line.lstrip().startswith("#"))
            break
    names = {Path(n).name for n in re.findall(r"[\w./+-]+\.dtb\b", text)}
    good = []
    for f in (BOOT / n for n in sorted(names)):
        if f.is_file():
            nodes = Tree(f.read_bytes()).walk()
            root = next(n[3] for n in nodes if n[0] == "/")
            its = sorted(struct.unpack(">Q", n[3]["opp-hz"])[0] for n in nodes if n[0].startswith("/cpu0-opp-table/") and "opp-hz" in n[3])
            if (root.get("model"), root.get("compatible"), its) == (model, fits, speeds):
                good.append(f)
    if len(good) != 1:
        raise No("the startup file this console uses was not found for sure")
    return good[0]


def put(f, data):
    """Writes beside it, reads it back from the card, and only then takes its place."""
    t = f.with_name(f.name + ".new")
    try:
        with open(t, "wb") as h:
            h.write(data)
            h.flush()
            os.fsync(h.fileno())
            if hasattr(os, "posix_fadvise"):
                os.posix_fadvise(h.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        if t.read_bytes() != data:
            raise No("the SD card did not keep the file right")
        os.replace(t, f)
    except OSError as e:
        raise No(f"the startup folder could not be written ({e.strerror})") from None
    finally:
        t.unlink(missing_ok=True)
    os.sync()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def note():
    try:
        return json.loads(NOTE.read_text())
    except (OSError, ValueError):
        return {}


def ctl(*a):
    try:
        return subprocess.run(["systemctl", *a], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    except OSError:
        return 1


def add():
    n = note()
    if n and (BOOT / n["file"]).is_file() and sha((BOOT / n["file"]).read_bytes()) == n["new"]:
        return
    f = startup_file()
    old = f.read_bytes()
    new = more(old)
    if shutil.disk_usage(BOOT).free < 3 * len(old) + 65536:
        raise No("there is no room in the startup folder of the SD card")
    keep = f.with_name(f.name + ".before-speeds")
    put(keep, old)
    (BOOT / README).write_text(
        "The quick panel added extra speeds to a startup file here.\r\n\r\nDoes the console not start any more? Put the SD card in a "
        f"computer, open this drive, and:\r\n\r\n  1. delete      {f.name}\r\n  2. rename      {keep.name}\r\n     to          {f.name}\r\n"
        "\r\nThat is the file from before, unchanged.\r\n")
    # held at the normal speeds from the first moment on; the panel lets go of it when Overclock is on
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(f"""[Unit]
Description=Starts with the normal speeds (quick panel, extra speeds)
After=local-fs.target
Before=emulationstation.service quickpanel.service
[Service]
Type=oneshot
ExecStart=/bin/sh -c 'for d in /sys/class/devfreq/*gpu*; do echo {GPU} > $$d/max_freq; done; echo 0 > /sys/devices/system/cpu/cpufreq/boost'
[Install]
WantedBy=multi-user.target
""")
    ctl("daemon-reload")
    if ctl("enable", UNIT.name):
        raise No("the service that keeps the normal speeds at the start could not be turned on")
    NOTE.parent.mkdir(parents=True, exist_ok=True)
    boot = ROOT / "proc/sys/kernel/random/boot_id"
    NOTE.write_text(json.dumps({"file": f.name, "old": sha(old), "new": sha(new), "gpu": GPU,
                                "boot": boot.read_text().strip() if boot.is_file() else ""}) + "\n")
    os.sync()
    put(f, new)          # last: only now does the next start change


def tidy():
    n = note()
    if n and (BOOT / n["file"]).is_file() and sha((BOOT / n["file"]).read_bytes()) == n["new"]:
        return          # it is in use: the file from before has to stay
    for f in [BOOT / README, *BOOT.glob("*.dtb.before-speeds"), *BOOT.glob("*.dtb.new")]:
        f.unlink(missing_ok=True)
    if UNIT.is_file():
        ctl("disable", UNIT.name)
        UNIT.unlink()
        ctl("daemon-reload")
    NOTE.unlink(missing_ok=True)


def remove():
    n = note()
    if n:
        f = BOOT / n["file"]
        keep = f.with_name(f.name + ".before-speeds")
        now = sha(f.read_bytes()) if f.is_file() else ""
        if now in (n["new"], ""):       # a system update may have brought its own file since: that one stays
            if not keep.is_file() or sha(keep.read_bytes()) != n["old"]:
                raise No("the file from before is missing or damaged, so nothing was changed")
            put(f, keep.read_bytes())
    tidy()
    os.sync()


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if what == "add":
            try:
                add()
            except (No, OSError):
                tidy()          # the startup file itself is written last, so it is still the old one
                raise
        elif what == "remove":
            remove()
        elif what == "state":
            print(startup_file(), json.dumps(note()))
        else:
            sys.exit("speeds.py add | remove | state")
    except (No, OSError, KeyError, struct.error) as e:
        print(str(e)[0].upper() + str(e)[1:])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
