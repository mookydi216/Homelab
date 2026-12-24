"""Tests for profiles.py — run: python test_profiles.py"""
from __future__ import annotations

import hashlib
import hmac
import tempfile
from pathlib import Path

from profiles import PBKDF2_ITERATIONS, Profiles


def _new() -> Profiles:
    return Profiles(Path(tempfile.mkdtemp()) / "profiles.json")


def test_create_and_verify():
    p = _new()
    p.create("alice", "s3cret", perms=["view", "files", "cloud"], quota_bytes=1000)
    assert p.exists("alice")
    assert p.verify("alice", "s3cret")
    assert not p.verify("alice", "wrong")
    assert not p.verify("nobody", "x")


def test_password_never_stored_clear():
    p = _new()
    p.create("bob", "hunter2")
    raw = (p.path).read_text()
    assert "hunter2" not in raw, "the plaintext password must never be written to disk"


def test_challenge_response_proof():
    p = _new()
    p.create("carol", "pw-pw-pw")
    salt = bytes.fromhex(p.login_salt("carol")["salt"])
    key = hashlib.pbkdf2_hmac("sha256", b"pw-pw-pw", salt, PBKDF2_ITERATIONS, dklen=32)
    challenge = b"random-challenge-bytes"
    proof = hmac.new(key, b"login" + challenge, hashlib.sha256).hexdigest()
    assert p.verify_proof("carol", proof, challenge)
    assert not p.verify_proof("carol", proof, b"different-challenge")
    assert not p.verify_proof("carol", "deadbeef", challenge)


def test_permissions():
    p = _new()
    p.create("dan", "pw", perms=["view", "media"])
    assert p.has_perm("dan", "media") and not p.has_perm("dan", "terminal")
    p.set_perms("dan", ["view", "cloud", "manage"])
    assert p.has_perm("dan", "manage") and not p.has_perm("dan", "media")
    try:
        p.set_perms("dan", ["bogus"]); assert False
    except ValueError:
        pass
    try:
        p.create("x", "pw", perms=["nope"]); assert False
    except ValueError:
        pass


def test_quota_accounting():
    p = _new()
    p.create("ed", "pw", quota_bytes=1000)
    assert p.within_quota("ed", 900)
    p.set_cloud_used("ed", 900)
    assert p.within_quota("ed", 100)
    assert not p.within_quota("ed", 101)
    # quota 0 = unlimited
    p.create("unl", "pw", quota_bytes=0)
    p.set_cloud_used("unl", 10 ** 12)
    assert p.within_quota("unl", 10 ** 9)


def test_dual_and_quota_changes_and_list():
    p = _new()
    p.create("fay", "pw", quota_bytes=500, dual_drive=False)
    p.set_dual("fay", True)
    p.set_quota("fay", 2000)
    row = next(r for r in p.list() if r["name"] == "fay")
    assert row["dual"] is True and row["quota"] == 2000


def test_duplicate_and_missing():
    p = _new()
    p.create("gus", "pw")
    try:
        p.create("gus", "pw2"); assert False
    except ValueError:
        pass
    try:
        p.perms("ghost"); assert False
    except KeyError:
        pass


def test_persistence():
    d = Path(tempfile.mkdtemp()) / "profiles.json"
    a = Profiles(d)
    a.create("hank", "pw", perms=["view", "cloud"], quota_bytes=42)
    b = Profiles(d)
    assert b.exists("hank") and b.has_perm("hank", "cloud") and not b.verify("hank", "nope")
    assert b.verify("hank", "pw")


def test_sees_changes_made_by_another_process():
    """`agent.py profile add` writes the file while the agent runs: the agent must see the new account
    and must not write over it on its next save."""
    d = Path(tempfile.mkdtemp()) / "profiles.json"
    agent = Profiles(d)
    agent.create("ann", "pw", perms=["cloud"])
    cli = Profiles(d)
    cli.create("ben", "pw2", perms=["cloud", "media"])
    assert agent.exists("ben") and agent.verify("ben", "pw2")
    agent.set_quota("ann", 5)                 # a save from the agent keeps ben
    assert Profiles(d).exists("ben") and Profiles(d).list()[0]["quota"] == 5


def test_names_are_safe_folder_names():
    from profiles import check_name

    p = _new()
    for bad in ("", " ", "a/b", "..", ".hidden", "x" * 33, "con", "trail."):
        try:
            p.create(bad, "pw")
            raise AssertionError(f"accepted {bad!r}")
        except ValueError:
            pass
    assert check_name(" Anna B ") == "Anna B"
    p.create("anna-1", "pw")
    assert p.exists("anna-1")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} profile tests passed")
