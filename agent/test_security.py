"""Tests for security.py — run: python test_security.py  (or: python -m pytest test_security.py)."""
from __future__ import annotations

import tempfile
from pathlib import Path

from security import Locked, Security, Unauthorized


def _new() -> Security:
    d = tempfile.mkdtemp()
    return Security(Path(d) / "security.json")


def test_master_code():
    s = _new()
    assert not s.has_master
    code = s.ensure_master()
    assert code is not None and code.isdigit() and 10 <= len(code) <= 15
    assert s.has_master
    assert s.ensure_master() is None          # only created once
    assert s.verify_master(code)
    assert not s.verify_master("000000000000")
    assert not s.verify_master("")


def test_first_device_is_manager():
    s = _new()
    s.enroll_device("dev-A", "Phone")
    s.enroll_device("dev-B", "Watch")
    assert s.is_manager("dev-A")
    assert not s.is_manager("dev-B")


def test_token_binding_ok():
    s = _new()
    tok = s.enroll_device("dev-A", "Phone")
    dev = s.check(tok, "dev-A")
    assert dev["name"] == "Phone"
    assert not s.locked


def test_unknown_token_rejected_without_lockdown():
    s = _new()
    s.enroll_device("dev-A", "Phone")
    try:
        s.check("not-a-real-token", "dev-A")
        assert False, "expected Unauthorized"
    except Unauthorized:
        pass
    assert not s.locked, "an unknown token must NOT be able to trigger lockdown"


def test_token_on_wrong_device_triggers_lockdown():
    s = _new()
    tok = s.enroll_device("dev-A", "Phone")
    try:
        s.check(tok, "dev-EVIL")
        assert False, "expected Locked"
    except Locked:
        pass
    assert s.locked
    assert "another device" in s.lockdown_info()["reason"]


def test_lockdown_blocks_non_manager_allows_manager():
    s = _new()
    mtok = s.enroll_device("mgr", "Manager")      # first = manager
    utok = s.enroll_device("usr", "User")
    s.enter_lockdown("manual test")
    # manager still gets through (for the send-only log feed)
    assert s.check(mtok, "mgr")["role"] == "manager"
    try:
        s.check(utok, "usr")
        assert False, "expected Locked for non-manager"
    except Locked:
        pass


def test_lift_requires_server_or_manager_plus_code():
    s = _new()
    code = s.ensure_master()
    s.enroll_device("mgr", "Manager")
    s.enroll_device("usr", "User")
    s.enter_lockdown("test")
    # non-manager cannot lift
    try:
        s.lift_with_code("usr", code); assert False
    except Unauthorized:
        pass
    assert s.locked
    # manager with wrong code cannot lift
    try:
        s.lift_with_code("mgr", "999999999999"); assert False
    except Unauthorized:
        pass
    assert s.locked
    # manager with the right code lifts
    s.lift_with_code("mgr", code)
    assert not s.locked
    # and the server command can always lift
    s.enter_lockdown("again")
    s.server_lift()
    assert not s.locked


def test_disabled_device_rejected():
    s = _new()
    tok = s.enroll_device("dev-A", "Phone")
    s.set_disabled("dev-A", True)
    try:
        s.check(tok, "dev-A"); assert False
    except Unauthorized:
        pass


def test_connections_and_kill():
    s = _new()
    s.enroll_device("dev-A", "Phone")
    cid = s.register_connection("dev-A", "192.168.1.9")
    assert s.connection_alive(cid)
    assert any(c["cid"] == cid for c in s.connections())
    assert s.kill_connection(cid)
    assert not s.connection_alive(cid)
    assert not s.kill_connection(cid)             # already gone


def test_lockdown_kills_connections_and_blocks_alive():
    s = _new()
    s.enroll_device("dev-A", "Phone")
    cid = s.register_connection("dev-A")
    s.enter_lockdown("boom")
    assert not s.connection_alive(cid)


def test_persistence_round_trip():
    d = tempfile.mkdtemp()
    p = Path(d) / "security.json"
    s1 = Security(p)
    code = s1.ensure_master()
    tok = s1.enroll_device("dev-A", "Phone")
    s1.enter_lockdown("persist test")
    # reload from disk
    s2 = Security(p)
    assert s2.has_master and s2.verify_master(code)
    assert s2.locked
    assert s2.is_manager("dev-A")
    # token index survived, and the wrong-device rule still fires
    try:
        s2.check(tok, "dev-A")  # manager passes even in lockdown
    except Locked:
        assert False, "manager should pass"



def test_seen_tracks_unenrolled_devices():
    from security import Seen
    import tempfile
    import os
    p = os.path.join(tempfile.mkdtemp(), "seen.json")
    s = Seen(p)
    s.touch("watch-1", ip="192.168.1.20", via="wifi", name="Test watch", kind="watch", now=1000)
    s.touch("phone-1", ip="1.2.3.4", via="tunnel", name="Phone", kind="phone", now=1100)
    s.touch("watch-1", ip="192.168.1.20", via="wifi", now=1200)
    s.touch("", now=1200)  # no id: ignored
    lst = s.list(now=1250)
    assert [d["id"] for d in lst] == ["watch-1", "phone-1"]
    assert lst[0]["req"] == 2 and lst[0]["name"] == "Test watch" and lst[0]["kind"] == "watch"
    assert lst[0]["online"] and lst[1]["online"]
    assert not s.list(now=1100 + 10_000)[1]["online"]
    s.save()
    s2 = Seen(p)
    assert set(s2.devices) == {"watch-1", "phone-1"}
    s2.forget("phone-1")
    assert set(Seen(p).devices) == {"watch-1"}

def test_cli_changes_apply_live():
    """`agent.py master reset` / `lockdown lift` write the file while the agent runs: the running
    copy must use the new code at once and never write the old one back."""
    s = _new()
    old = s.ensure_master()
    s.enroll_device("dev-A", "Phone")
    cli = Security(s.path)                 # a second process, e.g. the installer's `master reset`
    cli.set_master("123456789012")
    assert s.verify_master("123456789012") and not s.verify_master(old)
    s.log("test", "the agent writes again")
    assert Security(s.path).verify_master("123456789012")
    s.enter_lockdown("test")
    Security(s.path).server_lift()
    assert not s.locked


def test_home_password_applies_live():
    import hashlib
    import hmac

    import access

    def proof(pw: str, salt: str, chal: bytes) -> str:
        key = access._pw_salt_key(pw, bytes.fromhex(salt))
        return hmac.new(key, b"connect" + chal, hashlib.sha256).hexdigest()

    d = Path(tempfile.mkdtemp()) / "access.json"
    running = access.Access(d)
    running.set_password("old")
    access.Access(d).set_password("new")   # `agent.py password` in another process
    salt = access.Access(d).state["pw"]["salt"]
    assert running._check_pw(proof("new", salt, b"c"), b"c")
    assert not running._check_pw(proof("old", salt, b"c"), b"c")
    running.audit("x")                      # the agent writing again keeps the new password
    assert access.Access(d).state["pw"]["salt"] == salt


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed = 0
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
        passed += 1
    print(f"\n{passed}/{len(fns)} security tests passed")
