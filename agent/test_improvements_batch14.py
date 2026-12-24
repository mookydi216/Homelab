"""Tests for the fourteenth batch of TestMode-only improvements. Run: python test_improvements_batch14.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

import firmware_store
import metrics_store
import sshkeys
import tailscale


# --------------------------------------------------------------------------- tailscale
def test_tailscale_connection_helpers():
    assert tailscale.connection_label({"running": True}) == "connected"
    assert tailscale.connection_label({"state": "NeedsLogin"}) == "needs sign-in"
    assert tailscale.connection_label({"state": "NotInstalled"}) == "not installed"
    assert tailscale.connection_label({}) == "not installed"
    line = tailscale.connection_line({"running": True, "ip": "100.1.2.3"})
    assert "connected" in line and "100.1.2.3" in line
    assert "Tailscale: not installed" == tailscale.connection_line({})
    assert tailscale.needs_login({"state": "NeedsLogin"}) is True
    assert tailscale.needs_login({"running": True}) is False
    card = tailscale.setup_summary({"running": True, "ip": "100.1.2.3", "login_url": ""}, 8791)
    assert card["connected"] is True and card["url"] == "http://100.1.2.3:8791"
    assert tailscale.mode_text("") == "off"
    assert tailscale.mode_text("none") == "off"
    assert "automatic" in tailscale.mode_text("auto")
    assert "fixed address" in tailscale.mode_text("http://pc.ts.net:8791")


# --------------------------------------------------------------------------- sshkeys
_VALID = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEExampleBlobForTesting0123456789 ada@phone"


def test_sshkeys_key_helpers():
    assert sshkeys.key_type_label("ssh-ed25519") == "Ed25519"
    assert sshkeys.key_type_label("ssh-rsa") == "RSA"
    assert sshkeys.key_type_label("ecdsa-sha2-nistp256") == "ECDSA NISTP256"
    assert sshkeys.key_type_label("") == "unknown"
    fp = "SHA256:AbCdEfGhIjKlMnOpQrStUvWxYz1234567890"
    short = sshkeys.short_fingerprint(fp)
    assert "..." in short and short.startswith("SHA256") and short.endswith(fp[-5:])
    assert sshkeys.short_fingerprint("") == "-"
    entry = {"name": "Ada", "type": "ssh-ed25519", "fp": fp, "enabled": True}
    kl = sshkeys.key_line(entry)
    assert "Ada" in kl and "Ed25519" in kl and "enabled" in kl
    summ = sshkeys.keys_summary([entry, {**entry, "name": "Grace", "enabled": False}])
    assert summ["total"] == 2 and summ["enabled"] == 1 and summ["disabled"] == 1
    assert summ["by_type"] == {"Ed25519": 2} and "1 of 2 keys enabled" == summ["text"]

    assert sshkeys.mask_key(_VALID).startswith("ssh-ed25519 ••••")
    assert "ada@phone" in sshkeys.mask_key(_VALID)
    assert sshkeys.mask_key("") == ""


# --------------------------------------------------------------------------- firmware_store
def test_firmware_version_update_helpers():
    assert firmware_store.version_newer("2.9.0", "2.8.1") is True
    assert firmware_store.version_newer("2.8.1", "2.9.0") is False
    assert firmware_store.version_newer("2.8.1.2611152351", "2.8.1") is False  # only build stamp differs -> not newer
    assert firmware_store.version_newer("garbage", "2.8.1") is False
    line = firmware_store.update_line({"board": "tracker-t1000-e-lp", "has_firmware": True, "version": "2.8.1", "size": 500000})
    assert "v2.8.1" in line and "KB" in line
    assert "no firmware yet" in firmware_store.update_line({"board": "x", "has_firmware": False})
    summ = firmware_store.boards_summary([
        {"has_firmware": True}, {"has_firmware": True}, {"has_firmware": False}])
    assert summ == {"boards": 3, "ready": 2, "empty": 1, "text": "2 of 3 boards have firmware"}
    assert "Tracker" in firmware_store.board_label("tracker-t1000-e-lp")
    assert firmware_store.update_available("2.8.1", "2.9.0") is True
    assert firmware_store.update_available("2.9.0", "2.8.1") is False
    assert firmware_store.update_available("2.8.1", "") is False
    assert firmware_store.board_of("tracker-t1000-e-lp-firmware-tracker-2.8.1.zip") == "tracker-t1000-e-lp"


# --------------------------------------------------------------------------- metrics_store
def test_metrics_status_helpers():
    m = metrics_store.Metrics(Path(tempfile.mkdtemp()) / "m.db")
    assert "no samples yet" in m.latest_text()
    m.add({"cpu": 40, "mem": 60, "rx": 2048, "tx": 1024, "disks": []})
    m.add({"cpu": 60, "mem": 80, "rx": 4096, "tx": 2048, "disks": []})
    lt = m.latest_text()
    assert "CPU 50%" in lt and "memory 70%" in lt and "KiB/s" in lt
    cs = m.chart_summary(days=1)
    assert cs["points"] == 0  # nothing flushed to the DB yet
    assert cs["cpu_peak"] == 0 and cs["span_days"] == 0

    fl = metrics_store.forecast_line({"m": "/", "now": 80, "full_in_days": 20})
    assert "80% full" in fl and "20 days" in fl
    assert "months" in metrics_store.forecast_line({"m": "/", "now": 50, "full_in_days": 120})
    assert "already at the limit" in metrics_store.forecast_line({"m": "/", "now": 100, "full_in_days": 0})
    assert "not filling" in metrics_store.forecast_line({"m": "/", "now": 30, "full_in_days": None})
    al = metrics_store.anomaly_line({"what": "CPU", "now": 99, "usual": 20})
    assert "CPU" in al and "99" in al and "20" in al
    assert metrics_store.anomalies_text([]) == "all normal"
    txt = metrics_store.anomalies_text([{"what": "CPU", "now": 99, "usual": 20}, {"what": "Memory", "now": 95, "usual": 40}])
    assert "CPU" in txt and "Memory" in txt and ";" in txt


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
