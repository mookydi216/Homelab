"""shared_grants: sharing a folder between accounts; nothing escapes the shared folder."""
import pytest

import shared_grants as g


def test_share_resolve_and_modes(tmp_path):
    s = g.Grants(tmp_path / "grants.json")
    a = s.add("anna", "Trips/Lisbon", "bob", "r")
    assert s.resolve("bob", "Photos/x.jpg") is None                                   # bob's own cloud
    assert s.resolve("bob", "Shared with me/anna/Lisbon/day1/a.jpg") == ("anna", "Trips/Lisbon/day1/a.jpg", "r")
    assert s.resolve("bob", "Shared with me/anna/Lisbon") == ("anna", "Trips/Lisbon", "r")
    s.add("anna", "Trips/Lisbon", "bob", "rw")                                          # same folder again: new mode
    assert s.resolve("bob", "Shared with me/anna/Lisbon")[2] == "rw" and len(s.items) == 1
    assert [e["name"] for e in s.virtual_list("bob", "Shared with me")] == ["anna"]
    assert [e["name"] for e in s.virtual_list("bob", "Shared with me/anna")] == ["Lisbon"]
    assert s.virtual_list("bob", "Photos") is None
    assert g.Grants(tmp_path / "grants.json").resolve("bob", "Shared with me/anna/Lisbon")   # kept on disk
    assert s.remove(a["id"], "anna") and s.received("bob") == []


def test_refusals(tmp_path):
    s = g.Grants(tmp_path / "grants.json")
    s.add("anna", "Docs", "bob", "r")
    for bad in ("Shared with me/anna/Docs/../../secret", "Shared with me/anna/Other", "Shared with me/carl/Docs"):
        with pytest.raises(g.GrantError):
            s.resolve("bob", bad)
    with pytest.raises(g.GrantError):
        s.resolve("carl", "Shared with me/anna/Docs")                                   # not shared with carl
    with pytest.raises(g.GrantError):
        s.add("anna", "Docs", "anna", "r")                                              # with yourself
    with pytest.raises(g.GrantError):
        s.add("anna", "Docs", "bob", "x")                                               # unknown mode
    with pytest.raises(g.GrantError):
        s.add("bob", "Shared with me/anna/Docs", "carl", "r")                           # passing someone else's share on
    assert not s.remove(s.items[0]["id"], "bob")                                        # only the owner removes
