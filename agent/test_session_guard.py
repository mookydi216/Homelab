import session_guard as sg
import profiles as pm


H = {"user-agent": "Mozilla/5.0 Chrome/120", "accept-language": "en-GB", "sec-ch-ua": '"Chrome";v="120"', "cf-ipcountry": "PT"}


def test_same_browser_moving_network_is_fine():
    g = sg.Guard()
    assert g.check("t", H, "1.2.3.4") is None
    assert g.check("t", H, "5.6.7.8") is None  # wifi -> mobile, same country, same browser: one soft point


def test_stolen_token_other_browser_is_cut():
    g = sg.Guard()
    g.check("t", H, "1.2.3.4")
    why = g.check("t", {**H, "user-agent": "curl/8"}, "1.2.3.4", "anna")
    assert why and "different browser" in why
    assert g.check("t", H, "1.2.3.4") is None  # the binding was dropped; the caller has also removed the session
    assert g.recent()[0]["who"] == "anna"


def test_country_and_asn_and_tls():
    g = sg.Guard()
    g.check("a", H, "1.2.3.4")
    assert g.check("a", {**H, "cf-ipcountry": "RU"}, "9.9.9.9")
    h2 = {**H, "x-asn": "100", "x-tls-ja3": "aaa"}
    g.check("b", h2, "1.2.3.4")
    assert g.check("b", {**h2, "x-tls-ja3": "bbb"}, "1.2.3.4")
    g.check("c", {**H, "x-asn": "100"}, "1.2.3.4")
    assert g.check("c", {**H, "x-asn": "200"}, "1.2.3.4")  # asn alone scores 3 = the limit


def test_disabled():
    g = sg.Guard(enabled=False)
    g.check("t", H, "1.2.3.4")
    assert g.check("t", {**H, "user-agent": "x"}, "8.8.8.8") is None


def test_duress(tmp_path):
    p = pm.Profiles(tmp_path / "p.json")
    p.create("anna", "real-pass", ["cloud"])
    salt = bytes.fromhex(p.login_salt("anna")["salt"])
    import hashlib, hmac
    def proof(pw, ch):
        k = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, pm.PBKDF2_ITERATIONS, 32)
        return hmac.new(k, b"login" + ch, hashlib.sha256).hexdigest()
    assert not p.has_duress("anna")
    p.set_duress("anna", "fake-pass")
    ch = b"x" * 32
    assert p.verify_proof("anna", proof("real-pass", ch), ch) and not p.verify_duress_proof("anna", proof("real-pass", ch), ch)
    assert p.verify_duress_proof("anna", proof("fake-pass", ch), ch) and not p.verify_proof("anna", proof("fake-pass", ch), ch)
    import pytest
    with pytest.raises(ValueError):
        p.set_duress("anna", "real-pass")
    p.set_password("anna", "new")
    assert not p.has_duress("anna")
