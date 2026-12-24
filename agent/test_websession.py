"""A paired phone's web session (app_session): manager when the web UI is on, account only when accounts are on."""
from webui_server import WebUI


class Accts:
    enabled = True
    def any(self): return True
    def has(self, n): return n == "ana"
    def session(self, n, old): return old or "ps-" + n
    def perms(self, n): return ["books"]
    def end(self, t): pass


def test_manager_needs_web_password():
    ui = WebUI("pw12345678", "tok", "PC")
    t = ui.app_session("")
    assert t and ui._sessions[t]["acct"] == ""
    off = WebUI("", "tok", "PC")
    assert off.app_session("") == ""


def test_account_session_binds_the_profile():
    ui = WebUI("pw12345678", "tok", "PC", accounts=Accts())
    t = ui.app_session("ana")
    assert ui._sessions[t]["acct"] == "ana" and ui._sessions[t]["ps"] == "ps-ana"
    assert WebUI("pw12345678", "tok", "PC").app_session("ana") == ""  # no account sign-in on this server
