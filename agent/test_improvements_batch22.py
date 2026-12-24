"""Tests for the twenty-second batch of TestMode-only improvements. Run: python test_improvements_batch22.py"""
from __future__ import annotations

import modules
import server_update
import service
import session_guard


# --------------------------------------------------------------------------- service
def test_service_platform_port_tunnel_words():
    assert service.platform_word(True) == "Windows scheduled task"
    assert service.platform_word(False) == "Linux systemd service"
    assert service.port_word(8791, True) == "port 8791 is listening"
    assert service.port_word(8791, False) == "port 8791 is free"
    assert service.tunnel_line("https://abc.trycloudflare.com") == "https://abc.trycloudflare.com"
    assert service.tunnel_line("") == "not ready yet"
    assert service.service_word(True) == "running and answering"
    assert service.service_word(False) == "not responding"


def test_service_restart_result():
    assert service.restart_result(True, 8791) == "agent restarted and answering on port 8791"
    assert service.restart_result(False, 8791) == "agent did not come back on port 8791"


# --------------------------------------------------------------------------- modules
def test_modules_kind_module_audience_words():
    assert modules.kind_label("weather") == "weather station"
    assert modules.kind_label("homeassistant") == "Home Assistant"
    assert modules.kind_label("weird") == "weird"
    assert modules.kind_label("") == "module"
    line = modules.module_line({"name": "Desk sensor", "kind": "sensor", "enabled": True})
    assert line == "Desk sensor - sensor - enabled"
    assert "disabled" in modules.module_line({"name": "Cam", "kind": "camera"})
    assert modules.audience_word([]) == "everyone"
    assert modules.audience_word(["a"]) == "1 profile"
    assert modules.audience_word(["a", "b"]) == "2 profiles"


def test_modules_value_and_summary():
    assert modules.value_line({"label": "Temp", "value": 21, "unit": "C"}) == "Temp: 21 C"
    assert modules.value_line({"value": None}) == "reading: "
    s = modules.modules_summary([
        {"kind": "sensor", "enabled": True},
        {"kind": "sensor", "enabled": False},
        {"kind": "camera", "enabled": True},
    ])
    assert s["total"] == 3 and s["enabled"] == 2
    assert s["kinds"] == {"sensor": 2, "camera": 1}
    assert s["text"] == "2 of 3 modules enabled"


# --------------------------------------------------------------------------- session_guard
def test_session_guard_risk_verdict_words():
    assert session_guard.risk_word(0) == "clear"
    assert session_guard.risk_word(1) == "low"
    assert session_guard.risk_word(2) == "low"
    assert session_guard.risk_word(session_guard.LIMIT) == "high"
    assert session_guard.risk_word(10) == "high"
    assert session_guard.verdict_word(None) == "fine"
    assert session_guard.verdict_word([]) == "fine"
    assert session_guard.verdict_word(["different browser"]) == "cut"


def test_session_guard_reasons_event_summary():
    assert session_guard.reasons_text(None) == "no concerns"
    assert session_guard.reasons_text(["a", "b"]) == "a; b"
    assert session_guard.event_line({"who": "phone", "ip": "1.2.3.4", "why": ["different browser"]}) == \
        "phone - 1.2.3.4 - different browser"
    s = session_guard.guard_summary([
        {"ip": "1.2.3.4"}, {"ip": "1.2.3.4"}, {"ip": "5.6.7.8"}
    ])
    assert s["cut"] == 3 and s["addresses"] == ["1.2.3.4", "5.6.7.8"]
    assert s["text"] == "3 sessions cut"
    assert session_guard.guard_summary([])["text"] == "0 sessions cut"


# --------------------------------------------------------------------------- server_update
def test_server_update_state_version_words():
    assert server_update.state_word("done") == "up to date"
    assert server_update.state_word("failed") == "failed"
    assert server_update.state_word("restarting") == "restarting"
    assert server_update.state_word("") == "unknown"
    assert server_update.version_text("2.4.45") == "2.4.45"
    assert server_update.version_text(None) == "unknown"


def test_server_update_update_status_summary():
    assert server_update.update_word("2.4.45", None) == "no release found"
    assert server_update.update_word("2.4.45", "2.4.45") == "up to date"
    assert server_update.update_word("2.4.44", "2.4.45") == "update available: 2.4.44 → 2.4.45"
    sl = server_update.status_line({"state": "installing", "frm": "2.4.44", "to": "2.4.45", "detail": "copying files"})
    assert "installing" in sl and "2.4.44" in sl and "2.4.45" in sl and "copying files" in sl
    assert server_update.status_line({}) == "unknown"
    s = server_update.program_summary(["agent.py", "version.py", "vendor_x.py"])
    assert s["total"] == 3 and s["vendor"] == 1 and s["own"] == 2
    assert "1 bundled" in s["text"]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
