"""2026-11-30 owner bug: the Continue-row manga switch turned itself back on.
Run: python test_books_state_prefs.py"""
import server_app
server_app.load_routes()
import routes_library as rl


def test_old_device_cannot_erase_continue_manga_off():
    body = {"pos": {}, "marks": {}, "prefs": {"theme": "dark"}}
    rl._preserve_continue_pref({"prefs": {"continue_manga": False}}, body)
    assert body["prefs"]["continue_manga"] is False
    assert body["prefs"]["theme"] == "dark"


def test_explicit_new_choice_wins():
    body = {"prefs": {"continue_manga": True}}
    rl._preserve_continue_pref({"prefs": {"continue_manga": False}}, body)
    assert body["prefs"]["continue_manga"] is True


def test_missing_prefs_are_created_without_touching_other_keys():
    body = {"pos": {}}
    rl._preserve_continue_pref({"prefs": {"continue_manga": False}}, body)
    assert body["prefs"] == {"continue_manga": False}
    assert body["pos"] == {}


def test_old_copy_cannot_erase_new_read_marks():
    """2026-11-30 owner bug: read status not saving - a stale copy wiped marks the reader had just saved."""
    old = {"prefs": {"read": {"ch1": True, "ch2": True}}}
    body = {"pos": {}, "prefs": {"read": {"ch1": True}, "theme": "dark"}}
    rl._merge_read_marks(old, body)
    assert body["prefs"]["read"] == {"ch1": True, "ch2": True}
    assert body["prefs"]["theme"] == "dark"


def test_explicit_unread_wins_and_clears_the_place():
    old = {"prefs": {"read": {"ch1": True, "ch2": True}}}
    body = {"pos": {"ch2": {"i": 3, "f": 0.5, "at": 5}}, "prefs": {"read": {"ch2": False}}}
    rl._merge_read_marks(old, body)
    assert body["prefs"]["read"] == {"ch1": True}
    assert "ch2" not in body["pos"]


def test_body_without_prefs_keeps_old_marks():
    body = {"pos": {}}
    rl._merge_read_marks({"prefs": {"read": {"a": True}}}, body)
    assert body["prefs"]["read"] == {"a": True}
