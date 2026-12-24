"""python test_extras.py - seek pictures, clips, word list, button layouts, passkeys (throw-away folder)"""
import hashlib, json, os, subprocess, tempfile, time
from pathlib import Path
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
D = Path(tempfile.mkdtemp(prefix="extras-"))


def test_seek():
    import io, seek_previews as s
    from PIL import Image
    s.DIR = D / "prev"; v = D / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=5:d=130", "-g", "10", "-pix_fmt", "yuv420p", str(v)], check=True)
    assert s.plan(130) == (10.0, 13) and s.plan(7200)[1] == 200
    i = s.get("abcdef12", lambda: (v, 130.0)); assert i["state"] == "making"
    end = time.time() + 60
    while s.get("abcdef12", lambda: (v, 130.0))["state"] == "making" and time.time() < end: time.sleep(.2)
    i = s.get("abcdef12", lambda: None); assert i["state"] == "ready" and i["count"] == 13, i
    im = Image.open(io.BytesIO(s.sheet("abcdef12"))); assert im.size == (1920, i["h"] * 2)
    s.get("nofile12", lambda: (None, 500)); time.sleep(.3); assert s.get("nofile12", lambda: None)["state"] == "none"
    try: s.get("../../etc", lambda: None); raise SystemExit("bad id taken")
    except ValueError: pass


def test_clips():
    import game_clips as g
    g.STATE = D / "c.json"; r = D / "Videos"; (r / "Captures").mkdir(parents=True); (r / "Hades II").mkdir()
    def mk(p, age): p.write_bytes(b"x" * 200_000); os.utime(p, (time.time() - age,) * 2)
    mk(r / "Captures/Elden Ring 2026-12-19 21-04-11.mp4", 500); assert not g.job(r)["new"]
    mk(r / "Hades II/x.mp4", 100); mk(r / "Captures/now.mp4", 1)
    assert [x["game"] for x in g.rows(root=r)] == ["Hades II", "Elden Ring"]; assert len(g.job(r)["new"]) == 1 and "Hades II" in g.alerts()[0]["x"]


def test_words():
    import word_list as w, autosubs
    w.FILE = D / "w.json"; w.put("Anya"); w.put("Grand Line", "Grande Linha", "pt")
    assert w.wanted(["hello anya"], "pt") == {"Anya": "Anya"} and w.wanted(["the Grand Line"], "de") == {}
    seen = []
    def chat(p): seen.append(p); return "1| A anya foi.\n2| Vamos à grand line!"
    out = autosubs.translate([{"text": "Anya left."}, {"text": "To the Grand Line!"}], "en", "pt", chat)
    assert "Grand Line = Grande Linha" in seen[0] and [x["text"] for x in out] == ["A Anya foi.", "Vamos à Grande Linha!"], out
    f = D / "a.srt"; f.write_text("1\n00:00 --> 00:01\nI saw Loid here, and Loid ran.\nthen Loid left\n"); assert w.names_in(f) == ["Loid"]


def test_layouts():
    import pad_layouts as p, retro_sync
    p.STATE = D / "p.json"; p.save(D / "pushed", "gba", "Pokemon Emerald.gba", "A=B, b -> a, X=off")
    f = D / "pushed/retroarch/config/remaps/mGBA/Pokemon Emerald.rmp"; assert f.read_text() == 'input_player1_btn_a = "0"\ninput_player1_btn_b = "8"\ninput_player1_btn_x = "-1"\n'
    assert ".rmp" in retro_sync.PUSHED_EXT and "A = B" in p.rows()[0]["line"]
    for bad in (("gba", "../x", "A=B"), ("gba", "x", "Q=B"), ("xbox", "x", "A=B")):
        try: p.save(D / "pushed", *bad); raise SystemExit(f"took {bad}")
        except ValueError: pass
    p.remove(D / "pushed", "gba/Pokemon Emerald"); assert "btn" not in f.read_text() and not p.rows()


def test_passkeys():
    import passkeys as k
    P = k.Passkeys(D / "k.json"); host = "home.example.com"; key = ec.generate_private_key(ec.SECP256R1()); cred = b"c" * 32
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    def client(c, kind, origin="https://home.example.com"): return json.dumps({"type": kind, "challenge": c["challenge"], "origin": origin}).encode()
    def ad(flags, n, rp=host, extra=b""): return hashlib.sha256(rp.encode()).digest() + bytes([flags]) + n.to_bytes(4, "big") + extra
    att = b"\0" * 16 + (32).to_bytes(2, "big") + cred + b"cose"; c = P.challenge("add")
    P.add({"cid": c["cid"], "client": k.b64(client(c, "webauthn.create")), "auth": k.b64(ad(0x45, 0, extra=att)), "key": k.b64(spki), "id": k.b64(cred), "name": "Laptop"}, host)
    def login(use="login", origin="https://home.example.com", flags=5, n=1, rp=host, signer=key, at=host, kind="webauthn.get", c=None):
        c = c or P.challenge(use); raw, a = client(c, kind, origin), ad(flags, n, rp)
        return P.check({"cid": c["cid"], "client": k.b64(raw), "auth": k.b64(a), "sig": k.b64(signer.sign(a + hashlib.sha256(raw).digest(), ec.ECDSA(hashes.SHA256()))), "id": k.b64(cred)}, at)
    assert login() == "Laptop"; c = P.challenge("login"); assert login(n=2, c=c) == "Laptop"
    bad = {"same challenge twice": dict(n=3, c=c), "other site": dict(n=3, origin="https://evil.com"), "other rp": dict(n=3, rp="evil.com"), "no finger": dict(n=3, flags=1), "copied": dict(n=2),
           "other key": dict(n=3, signer=ec.generate_private_key(ec.SECP256R1())), "wrong use": dict(n=3, use="add"), "create as login": dict(n=3, kind="webauthn.create"), "plain http": dict(n=3, origin="http://home.example.com")}
    for why, a in bad.items():
        try: login(**a)
        except k.Refused: continue
        raise SystemExit(f"accepted: {why}")
    assert login(n=3) == "Laptop"; assert P.remove(P.rows()[0]["id"]) and not P.rows()


def test_passkey_on_the_web_page():
    """Made only from a manager session; then it signs in alone; not for strangers, not for accounts, not without a session."""
    import asyncio, passkeys as k, test_webui_approval as w
    ui = w.make(key_file=None); ui.passkeys = k.Passkeys(D / "k2.json"); said = []; ui.on_passkey = lambda t, ip: said.append(t); host = "home.example.com"
    key = ec.generate_private_key(ec.SECP256R1()); cred = b"d" * 32
    async def call(what, body=None, bearer="", method="POST"):
        out = {}
        async def receive(): return {"type": "http.request", "body": json.dumps(body or {}).encode(), "more_body": False}
        async def send(m): out.update(m if m["type"].endswith("start") else {"body": m["body"]})
        hs = [(b"host", host.encode()), (b"cf-ray", b"x"), (b"cf-connecting-ip", b"203.0.113.9")] + ([(b"authorization", f"Bearer {bearer}".encode())] if bearer else [])
        await ui.handle({"type": "http", "method": method, "path": "/ui/passkey/" + what, "headers": hs, "client": ("127.0.0.1", 1), "scheme": "http"}, receive, send, None)
        return out["status"], json.loads(out["body"])
    async def go():
        assert (await call("start"))[0] == 404
        for x in ("new", "add", "remove"): assert (await call(x))[0] == 401
        assert (await call("list", method="GET", bearer="wrong"))[0] == 401
        assert (await call("new", bearer=ui._mint_decoy("x")))[0] == 401
        s = ui._mint(""); c = (await call("new", bearer=s))[1]
        cd = json.dumps({"type": "webauthn.create", "challenge": c["challenge"], "origin": "https://" + host}).encode(); rp = hashlib.sha256(host.encode()).digest()
        att = rp + bytes([0x45]) + bytes(4) + bytes(16) + (32).to_bytes(2, "big") + cred
        r = await call("add", {"cid": c["cid"], "client": k.b64(cd), "auth": k.b64(att), "id": k.b64(cred), "name": "Laptop",
                       "key": k.b64(key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))}, bearer=s); assert r[0] == 200, r
        async def login(signer):
            c = (await call("start"))[1]; cd = json.dumps({"type": "webauthn.get", "challenge": c["challenge"], "origin": "https://" + host}).encode(); a = rp + bytes([5]) + bytes(4)
            return await call("login", {"cid": c["cid"], "id": k.b64(cred), "client": k.b64(cd), "auth": k.b64(a), "sig": k.b64(signer.sign(a + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256())))})
        ok = await login(key); assert ok[0] == 200 and ui._sessions[ok[1]["session"]]["acct"] == "" and "signed in with the passkey Laptop" in said
        bad = ec.generate_private_key(ec.SECP256R1()); assert [(await login(bad))[0] for _ in range(5)] == [401] * 5 and (await login(key))[0] == 429
    asyncio.run(go())


if __name__ == "__main__":
    for n, t in list(globals().items()):
        if n.startswith("test_"): t(); print("ok", n)
