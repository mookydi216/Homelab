#!/usr/bin/env python3
"""Unit tests for sshkeys.py (multiple SSH access key management). Run: python3 test_sshkeys.py"""
import base64
import os
import tempfile
from pathlib import Path

import sshkeys

PASS = 0


def check(cond: bool, msg: str) -> None:
    global PASS
    assert cond, "FAIL: " + msg
    PASS += 1
    print("  ok ", msg)


def a_key(comment: str = "me@pc", seed: bytes = b"") -> str:
    # Unique 32-byte "key material" per call so distinct keys have distinct fingerprints.
    mat = (seed or os.urandom(32))
    blob = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519" + mat).decode()
    return f"ssh-ed25519 {blob} {comment}"


def main() -> None:
    check(sshkeys.validate_key(a_key())[0] == "ssh-ed25519", "valid ed25519 key parses")
    try:
        sshkeys.validate_key("not a key"); check(False, "bad key should raise")
    except ValueError:
        check(True, "garbage key rejected")
    try:
        sshkeys.validate_key("ssh-ed25519 !!!notbase64!!!"); check(False, "bad base64 should raise")
    except ValueError:
        check(True, "non-base64 blob rejected")
    check(sshkeys.fingerprint(a_key()).startswith("SHA256:"), "fingerprint is SHA256:")

    with tempfile.TemporaryDirectory() as d:
        state = Path(d) / "ssh_keys.json"
        auth1 = Path(d) / "a" / "authorized_keys"
        auth2 = Path(d) / "b" / "authorized_keys"
        sk = sshkeys.SshKeys(state, [auth1, auth2])
        alice = a_key("alice@laptop", seed=b"A" * 32)
        e = sk.add("Alice laptop", alice)
        check(e["id"] in [k["id"] for k in sk.list()], "add registers the key")
        check(auth1.read_text().strip().endswith("alice@laptop"), "key rendered to file 1")
        check(auth2.read_text().strip().endswith("alice@laptop"), "key rendered to file 2 (multi-target)")

        sk.add("Bob phone", a_key("bob@phone", seed=b"B" * 32))
        check(len(sk.list()) == 2, "multiple keys coexist (multiple SSH access)")
        check(len(auth1.read_text().strip().splitlines()) == 2, "both keys in authorized_keys")

        try:
            sk.add("dup", alice); check(False, "duplicate blob should raise")
        except ValueError:
            check(True, "duplicate key rejected")

        kid = sk.list()[0]["id"]
        sk.set_enabled(kid, False)
        check(len(auth1.read_text().strip().splitlines()) == 1, "disabled key drops out of the file")
        sk.remove(kid)
        check(len(sk.list()) == 1, "remove deletes the key")

        # reload from disk keeps state
        sk2 = sshkeys.SshKeys(state, [auth1])
        check(len(sk2.list()) == 1, "state persists across reload")

    print(f"\nALL {PASS} sshkeys tests passed")


if __name__ == "__main__":
    main()
