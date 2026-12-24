"""The open buttons and the layer, with a made-up keyboard (F21-F24) so nothing on the console reacts. Run as root next to ./qp."""
import evdev, fcntl, glob, os, re, select, struct, subprocess as sp, time
from evdev import ecodes as e
K = [e.KEY_F21, e.KEY_F22, e.KEY_F23, e.KEY_F24]
class Keys:      # the 4.4 kernel only knows the old way of making a device
    def __init__(s):
        s.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK); fcntl.ioctl(s.fd, 0x40045564, e.EV_KEY)
        for k in K: fcntl.ioctl(s.fd, 0x40045565, k)
        os.write(s.fd, struct.pack("80sHHHHi", b"QuickPanel test keys", 3, 1, 1, 1, 0) + bytes(4 * 64 * 4)); fcntl.ioctl(s.fd, 0x5501)
    def write(s, t, c, v): os.write(s.fd, struct.pack("llHHi", 0, 0, t, c, v))
    def syn(s): s.write(0, 0, 0)
    def close(s): fcntl.ioctl(s.fd, 0x5502); os.close(s.fd)
ui = Keys(); time.sleep(1); dev = next(p for p in evdev.list_devices() if evdev.InputDevice(p).name == "QuickPanel test keys")
other = evdev.InputDevice(dev)      # stands in for the game: what does it see?
def seen():
    out = []
    while select.select([other], [], [], .05)[0]: out += [(K.index(x.code), x.value) for x in other.read() if x.type == e.EV_KEY]
    return out
def key(i, v): ui.write(e.EV_KEY, K[i], v); ui.syn()
def tap(i): key(i, 1); time.sleep(.05); key(i, 0); time.sleep(.05)
def run(combo, secs, *more): 
    p = sp.Popen(["./qp", "test-listen", dev, combo, "400", str(secs), *more], stdout=sp.PIPE, text=True); assert p.stdout.readline().startswith("ready"); time.sleep(.1); return p
bad = 0
def check(n, good, note=""):
    global bad
    bad += not good; print("ok  " if good else "FAIL", n, note, flush=True)
two = f"{K[0]}+{K[1]}"; three = f"{K[0]}+{K[1]}+{K[2]}"
p = run(two, 9)
key(0, 1); key(1, 1); time.sleep(.2); key(1, 0); key(0, 0); time.sleep(.4); s = seen(); check("a short press opens nothing and the game sees it", s == [(0, 1), (1, 1), (1, 0), (0, 0)], s)
key(0, 1); key(1, 1); key(2, 1); time.sleep(.6); [key(i, 0) for i in (2, 1, 0)]; s = seen(); check("another button held too: not opened", len(s) == 6, s)
for n in range(3):
    key(0, 1); key(1, 1); time.sleep(.55); s = seen(); check("opened: the game is told the combo went up", sorted(s) == [(0, 0), (0, 1), (1, 0), (1, 1)], s)
    key(0, 0); key(1, 0); time.sleep(.05); tap(3); time.sleep(.25); s = seen(); check("panel button stays hidden from the game", s == [], s)
tap(2); s = seen(); check("after closing the game has its buttons back", s == [(2, 1), (2, 0)], s)
st = open(f"/proc/{p.pid}/status").read(); print("memory:", re.findall(r"(VmRSS|RssAnon):\s+(\d+ kB)", st)); print(p.communicate()[0])
p = run(three, 3); key(0, 1); key(1, 1); time.sleep(.5); a = len(seen()); key(2, 1); time.sleep(.55); check("combo of 3", (2, 0) in seen() and a == 2); [key(i, 0) for i in range(3)]; tap(3); p.communicate()
p = run(two, 12); t = lambda: sum(map(int, open(f"/proc/{p.pid}/stat").read().split()[13:15])); sw = lambda: int(re.search(r"\nvoluntary_ctxt_switches:\s+(\d+)", open(f"/proc/{p.pid}/status").read())[1])
a, b = t(), sw(); time.sleep(10); check("waiting costs nothing", t() == a, f"{(t()-a)*10} ms processor time and {sw()-b} wake-ups in 10 s"); p.terminate(); p.wait()
# taken pad is given back when the program is stopped or killed
for how in ("terminate", "kill"):
    p = run(two, 9); key(0, 1); key(1, 1); time.sleep(.5); key(0, 0); key(1, 0); getattr(p, how)(); p.wait(); time.sleep(.1); seen(); tap(2); s = seen(); check(how + " while open: buttons are back", len(s) == 2, s)
    n = sp.run("grep -A7 win0-0 /sys/kernel/debug/dri/0/summary | head -1", shell=True, capture_output=True, text=True).stdout; check(how + " while open: layer is gone", "DISABLED" in n, n.strip())
ui.close(); print("FAILED" if bad else "all good", bad)
