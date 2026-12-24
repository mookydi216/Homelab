"""dnsfilter.py: list parsing, question parsing, blocking of parents, the blocked reply, allow/deny, caching."""
import struct
import tempfile
from pathlib import Path

import dnsfilter as d


def query(name, qtype=1, ident=0x1234):
    q = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"
    return struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0) + q + struct.pack(">HH", qtype, 1)


def mk(**kw):
    f = d.DnsFilter(Path(tempfile.mkdtemp()), lists=[], **kw)
    f._forward = lambda q: q[:2] + b"\x81\x80" + q[4:]  # a fake upstream: echoes the question
    return f


def test_parse_hosts_both_formats():
    s = d.parse_hosts("# c\n127.0.0.1 localhost\n0.0.0.0 ads.example.com tracker.test # x\nplain.example\nbad name\n")
    assert s == {"ads.example.com", "tracker.test", "plain.example"}


def test_question_and_blocked_reply():
    q = query("Ads.Example.com")
    assert d.question(q)[:3] == ("ads.example.com", 1, 1)
    f = mk()
    f.blocked = {"example.com"}
    a = f.answer(q)
    assert a[:2] == q[:2] and a[-4:] == bytes(4) and struct.unpack(">H", a[6:8])[0] == 1   # ID kept, 0.0.0.0 answer
    aaaa = f.answer(query("x.example.com", 28))
    assert aaaa[-16:] == bytes(16)
    assert f.stats["blocked"] == 2 and f.top["ads.example.com"] == 1


def test_allow_beats_block_and_unlisted_goes_upstream():
    f = mk()
    f.blocked = {"example.com"}
    f.edit("allow", "good.example.com", True)
    assert not f.is_blocked("good.example.com") and f.is_blocked("bad.example.com") and not f.is_blocked("other.org")
    r = f.answer(query("other.org", ident=7))
    assert r[:2] == b"\x00\x07" and f.stats["blocked"] == 0
    f.edit("deny", "other.org", True)
    assert f.is_blocked("other.org") and Path(f.folder / "dns-deny.txt").read_text() == "other.org"


def test_garbage_is_ignored_and_disabled_lets_everything_through():
    f = mk()
    assert f.answer(b"\x00\x01") is None and f.answer(b"") is None
    f.blocked, f.enabled = {"example.com"}, False
    assert f.answer(query("a.example.com")) is not None and f.stats["blocked"] == 0
    try:
        f.edit("deny", "not a domain", True)
        assert False
    except ValueError:
        pass
