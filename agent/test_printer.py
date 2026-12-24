"""python test_printer.py (no printer, no camera, throw-away folder)"""
import io, json, struct, tempfile, threading, zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import numpy as np
from PIL import Image
import printer as p

D = Path(tempfile.mkdtemp(prefix="printer-")); p.STATE, p.THUMBS = D / "s.json", D / "t"


def cube(s=20.0):
    q = [(0,1,3),(0,3,2),(4,7,5),(4,6,7),(0,5,1),(0,4,5),(2,3,7),(2,7,6),(0,2,6),(0,6,4),(1,5,7),(1,7,3)]
    v = np.array([[x, y, z] for z in (0, s) for y in (0, s) for x in (0, s)], float); return v[np.array(q)]


def stl(t): return b"\0" * 80 + struct.pack("<I", len(t)) + b"".join(struct.pack("<12fH", 0, 0, 0, *x.reshape(-1), 0) for x in t)


def test_models():
    t = p.read_stl(stl(cube())); assert t.shape == (12, 3, 3)
    asc = "solid a\n" + "".join("facet normal 0 0 0\nouter loop\n" + "".join("vertex %g %g %g\n" % tuple(v) for v in x) + "endloop\nendfacet\n" for x in cube()); assert np.allclose(p.read_stl(asc.encode()), t)
    m = p.measure(t); assert m["size"] == "20 x 20 x 20 mm" and m["fits"] and 3 <= m["g"] <= 10, m
    assert not p.measure(cube(250))["fits"]
    im = np.asarray(Image.open(io.BytesIO(p.draw(t)))); assert im.shape == (500, 500, 3) and (im[..., 0] > 100).mean() > .3
    ns = 'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"'; f = D / "a.3mf"
    with zipfile.ZipFile(f, "w") as z: z.writestr("3D/3dmodel.model", f'<model {ns}><resources><object><mesh><vertices><vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/><vertex x="0" y="1" z="0"/></vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object></resources></model>')
    assert p.read_3mf(f).shape == (1, 3, 3)
    g = D / "a.gcode"; import base64; b = io.BytesIO(); Image.new("RGB", (32, 32)).save(b, "PNG"); g.write_text("; thumbnail begin 32x32 9\n; " + base64.b64encode(b.getvalue()).decode() + "\n; thumbnail end\nG1\n; filament used [g] = 12.4\n; estimated printing time (normal mode) = 1h 2m\n")
    i = p.gcode_info(g); assert i["pic"] == b.getvalue() and i["g"] == 12 and i["time"] == "1h 2m"


def test_library():
    (D / "lib").mkdir(); (D / "lib/My_box.stl").write_bytes(stl(cube())); p.folders = lambda: [D / "lib"]
    k = next(iter(p.models(True))); pic, f = p.preview(k); assert pic[:2] == b"\xff\xd8" and f["size"].startswith("20") and "20 x 20" in p.model_rows("box")[0]["line"]
    try: p.send(k); raise SystemExit("sent a model that is not sliced")
    except ValueError: pass


def test_watching_needs_three_clear_answers():
    assert p.judge("FAILED") is True and p.judge("Fine.") is False and p.judge("") is None and p.judge("not failed") is None and p.judge("it failed but fine") is None
    p.save({**p.state(), "kind": "octoprint", "url": "http://x", "camera": "http://x/c"}); did = []
    n = {"state": "Printing", "busy": True, "file": "a.gcode", "used_mm": 100.0, "pct": 5}
    for a in ("FAILED", "FAILED", "fine", "FAILED", "", "FAILED"): p.tick(lambda: n, lambda: a, did.append)
    assert did == []; p.tick(lambda: n, lambda: "FAILED", did.append); assert did == ["pause"] and "paused" in p.alerts()[0]["x"]


def test_filament():
    p.save({"kind": "octoprint", "url": "http://x", "watch": False}); p.spool_add("Black", "PLA", "1000"); s = p.state()["spools"][0]["id"]
    n = {"state": "Printing", "busy": True, "file": "b", "used_mm": 5000.0, "pct": 50}; p.tick(lambda: n)
    p.tick(lambda: {"state": "Finished", "busy": False, "file": "b", "used_mm": 10000.0}); left = p.state()["spools"][0]["left"]
    assert abs(1000 - left - p.grams(10000)) < .2 and 29 < p.grams(10000) < 30.5 and p.state()["log"][0]["file"] == "b"
    p.tick(lambda: {"state": "Finished", "busy": False, "file": "b", "used_mm": 10000.0}); assert p.state()["spools"][0]["left"] == left       # booked once
    p.spool_do(s, "left", "40,5"); assert any("almost empty" in a["x"] for a in p.alerts()); p.spool_do(s, "remove"); assert not p.state()["spools"]


def test_a_spool_added_during_the_slow_call_stays():
    p.save({"kind": "octoprint", "url": "http://x", "watch": False})
    def slow(): p.spool_add("Late", "PLA", "500"); return {"state": "Printing", "busy": True, "file": "c", "used_mm": 5.0, "pct": 1}
    p.tick(slow); assert [s["name"] for s in p.state()["spools"]] == ["Late"] and p.state()["job"]["file"] == "c"


def test_talks_to_both_programs():
    seen = []
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def out(self, o, c=200): b = json.dumps(o).encode(); self.send_response(c); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        def do_GET(self):
            if self.headers.get("X-Api-Key") != "k": return self.out({}, 403)
            self.out({"/api/version": {"server": "1"}, "/api/printer": {"temperature": {"tool0": {"actual": 210.2}, "bed": {"actual": 60}}, "state": {"flags": {"printing": True}}},
                      "/api/job": {"job": {"file": {"name": "x.gcode"}, "filament": {"tool0": {"length": 2000}}}, "progress": {"completion": 50, "printTimeLeft": 3700}}}.get(self.path, {}), 200 if self.path.startswith("/api") else 404)
        def do_POST(self): seen.append((self.path, self.rfile.read(int(self.headers["Content-Length"])))); self.out({})
    s = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start(); u = f"127.0.0.1:{s.server_port}"
    p.save({})
    try: p.connect("", u, "bad", ""); raise SystemExit("wrong key accepted")
    except ValueError: pass
    assert "OctoPrint" in p.connect("", u, "k", "")["message"]; n = p.now(); assert (n["state"], n["nozzle"], n["pct"], n["used_mm"]) == ("Printing", 210, 50, 1000.0) and p.page()["left"] == "1 h 1 min"
    p.command("pause"); assert seen[-1][0] == "/api/job" and json.loads(seen[-1][1]) == {"command": "pause", "action": "pause"}; s.shutdown()


if __name__ == "__main__":
    for n, t in list(globals().items()):
        if n.startswith("test_"): t(); print("ok", n)
