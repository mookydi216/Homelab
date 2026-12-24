"""python test_vault_desktop.py - the computer's password vault and the browser add-on's rules (no server, no browser)"""
import base64, json, sys, time
from pathlib import Path
for d in (Path.home() / "projects/kicad-projects/Homelab-github/desktop", Path(__file__).resolve().parent.parent / "desktop"):
    if (d / "vault_desktop.py").exists(): sys.path.insert(0, str(d)); break
import vault_desktop as v
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
v.ITER = 1000
b = lambda x: base64.b64encode(x).decode()


class Server:
    def __init__(s, rows, pw="pass"):
        s.salt, iv = b"s" * 16, b"i" * 12; s.key = v.derive(pw, s.salt); s.after = None
        s.blob = {"salt": b(s.salt), "iv": b(iv), "ciphertext": b(AESGCM(s.key).encrypt(iv, json.dumps(rows).encode(), None)), "updated_at": 1.0, "recovery": {"salt": "r"}}
    def rows(s): return json.loads(AESGCM(s.key).decrypt(base64.b64decode(s.blob["iv"]), base64.b64decode(s.blob["ciphertext"]), None))
    def __call__(s, m, p, body=None):
        assert p == "/v1/vault/state"
        if m == "GET": return dict(s.blob)
        if s.after: f, s.after = s.after, None; f()
        if body["prev_updated_at"] != s.blob["updated_at"]: e = RuntimeError("409"); e.code = 409; raise e
        assert "password" not in json.dumps(body); s.blob = {**body, "updated_at": s.blob["updated_at"] + 1}; return {}


E = {"id": "1", "title": "GitHub", "username": "me", "password": "old", "domain": "github.com", "totpSecret": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", "kind": "login", "somethingNew": 7}


def test_codes_and_sites():
    assert v.code({**E, "totpDigits": 8}, 59) == "94287082" and v.code({**E, "totpDigits": 8}, 1111111109) == "07081804"      # RFC 6238
    assert v.fits("github.com", "www.github.com") == 3 and v.fits("github.com", "gist.github.com") == 2
    for s, h in (("github.com", "evilgithub.com"), ("github.com", "github.com.evil.io"), ("login.a.com", "a.com"), ("github.io", "me.github.io"), ("", "a.com")): assert v.fits(s, h) == 0, (s, h)
    p = v.make_password(); assert len(p) == 20 and len({v.make_password() for _ in range(50)}) == 50


def test_vault():
    t = [1000.0]; s = Server([E]); x = v.Vault(s, lambda: t[0])
    for bad in ("no",):
        try: x.unlock(bad); raise SystemExit("wrong passphrase opened it")
        except ValueError: pass
    assert x.locked() and x.unlock("pass") == 1; x.save({"id": "1", "password": "new"}); r = s.rows()[0]
    assert r["password"] == "new" and r["somethingNew"] == 7 and r["passwordChanged"] == 1000 and s.blob["recovery"] == {"salt": "r"}
    # another device saves in between: both changes are there
    o = v.Vault(s, lambda: t[0]); o.unlock("pass"); s.after = lambda: o.save({"title": "Phone", "password": "p"}); x.save({"title": "PC", "password": "q"})
    assert [e["title"] for e in s.rows()] == ["GitHub", "Phone", "PC"]; t[0] += 301
    try: x.rows(); raise SystemExit("did not lock")
    except v.Locked: pass
    assert x._key == b"" and x._rows == []


def test_addon():
    s = Server([E, {"id": "2", "kind": "card", "title": "Visa", "domain": "github.com", "cardNumber": "4111"}]); x = v.Vault(s); kept = []; a = v.Addon(x, [], lambda k: kept.append(len(k)))
    O, H = "chrome-extension://abc", "127.0.0.1:47811"
    assert a.handle("pair", {"code": ""}, O, H, "")[0] == 403; c = a.new_code()
    assert a.handle("pair", {"code": c}, "https://evil.com", H, "")[0] == 403 and a.handle("pair", {"code": c}, O, "evil.com:47811", "")[0] == 403 and a.handle("pair", {"code": c}, "", H, "")[0] == 403
    tok = a.handle("pair", {"code": c}, O, H, "")[1]["token"]; assert kept == [1] and tok not in str(a.keys) and a.handle("pair", {"code": c}, O, H, "")[0] == 403
    c = a.new_code(); wrong = "000000" if c != "000000" else "111111"; [a.handle("pair", {"code": wrong}, O, H, "") for _ in range(5)]; assert a.handle("pair", {"code": c}, O, H, "")[0] == 403    # guessing stops
    ask = lambda w, d, t=tok, o=O: a.handle(w, d, o, H, t)
    assert ask("find", {"host": "github.com"}, "x")[0] == 401 and ask("find", {"host": "github.com"})[0] == 423; x.unlock("pass")
    f = ask("find", {"host": "gist.github.com"})[1]["rows"]; assert [r["id"] for r in f] == ["1"] and "old" not in json.dumps(f)
    assert ask("find", {"host": "evil.com"})[1]["rows"] == [] and ask("get", {"host": "evil.com", "id": "1"})[0] == 403 and ask("get", {"host": "github.com", "id": "2"})[0] == 403
    g = ask("get", {"host": "github.com", "id": "1"})[1]; assert g["password"] == "old" and len(g["code"]) == 6
    assert ask("save", {"host": "github.com", "user": "ME", "password": "n2", "ask": 1})[1] == {"ask": "change"} and s.rows()[0]["password"] == "old"
    ask("save", {"host": "github.com", "user": "ME", "password": "n2"}); ask("save", {"host": "new.org", "user": "u", "password": "z"}); assert s.rows()[0]["password"] == "n2" and s.rows()[-1]["domain"] == "new.org"


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"): f(); print("ok", n)
