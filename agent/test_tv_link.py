"""Tests for the physical TV link: HDMI / DisplayPort ports, CEC commands, DDC/CI, display detection.
Run: python test_tv_link.py
"""
from __future__ import annotations

from unittest.mock import patch

import tv_link as tl


def test_ports_and_normalize():
    cfg = {"hdmi_ports": 2, "dp_ports": 1, "output": "hdmi1", "cec_enabled": True}
    with patch.object(tl, "_cfg", lambda: cfg):
        assert [p["id"] for p in tl.port_list()] == ["hdmi1", "hdmi2", "dp1"]
        assert tl.port_list()[0]["cec"] is True and tl.port_list()[2]["cec"] is False
    for raw, want in (("HDMI 1", "hdmi1"), ("hdmi1", "hdmi1"), ("DisplayPort 2", "dp2"),
                      ("DP2", "dp2"), ("hdmi_3", "hdmi3")):
        assert tl.normalize(raw) == want, raw
    for bad in ("", "vga1", "hdmi0", "hdmi9"):
        try:
            tl.normalize(bad)
            raise AssertionError(bad)
        except tl.TvLinkError:
            pass
    print("  ok  ports + output names")


def test_cec_commands():
    calls: list[tuple[list[str], str]] = []

    def fake_run(cmd: list[str], *, stdin: str = "", timeout: int = 15) -> tuple[int, str]:
        calls.append((cmd, stdin))
        return 0, "CEC TRAFFIC\ncommand sent"

    with patch.object(tl, "_run", fake_run), patch.object(tl, "cec_binary", lambda: "cec-client"):
        for name, raw in (("on", "on 0"), ("power_on", "on 0"), ("standby", "standby 0"),
                          ("active_source", "as"), ("volume_up", "volup"), ("volume_down", "voldown"),
                          ("mute", "mute")):
            out = tl.cec_command(name)
            assert out["ok"] and out["command"] == raw, name
            assert calls[-1][1] == raw + "\n"
        assert tl.cec_command("osd", "Hello TV")["command"] == "osd Hello TV"
        assert tl.cec_command("mute")["detail"] == "command sent"
        try:
            tl.cec_command("explode")
            raise AssertionError("unknown command accepted")
        except tl.TvLinkError:
            pass
        with patch.object(tl, "cec_binary", lambda: ""):
            try:
                tl.cec_command("on")
                raise AssertionError("CEC worked without a client")
            except tl.TvLinkError as e:
                assert "libCEC" in str(e)
    print("  ok  CEC command mapping + missing-adapter hint")


def test_select_hdmi_dp_and_disabled():
    cfg = {"hdmi_ports": 2, "dp_ports": 1, "output": "hdmi1", "cec_enabled": True}
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *, stdin: str = "", timeout: int = 15) -> tuple[int, str]:
        calls.append(cmd)
        return 0, "ok"

    def which(name: str) -> str:
        return "/usr/bin/ddcutil" if name == "ddcutil" else ""

    with patch.object(tl, "_cfg", lambda: cfg), patch.object(tl, "_run", fake_run), \
         patch.object(tl, "cec_binary", lambda: "cec-client"), patch.object(tl.shutil, "which", which):
        hdmi = tl.select("hdmi1")
        assert [a["command"] for a in hdmi["actions"]] == ["on 0", "as"], hdmi
        assert hdmi["port"]["kind"] == "hdmi" and not hdmi["hints"]

        calls.clear()
        dp = tl.select("dp1")
        assert [a["command"] for a in dp["actions"]] == ["ddcutil setvcp 60 0xf"], dp
        assert any("no HDMI-CEC" in h for h in dp["hints"])
        assert dp["port"]["cec"] is False

        off = tl.select("hdmi1", cec=False)
        assert off["actions"] == [] and "off" in off["hints"][0]

        with patch.object(tl, "cec_binary", lambda: ""):
            missing = tl.select("hdmi1")
            assert missing["actions"] == [] and "libCEC" in missing["hints"][0]

        try:
            tl.select("vga1")
            raise AssertionError("unknown output accepted")
        except tl.TvLinkError:
            pass
    print("  ok  HDMI CEC switch, DP DDC/CI, CEC off + missing adapter")


def test_detect_and_link_state():
    cfg = {"hdmi_ports": 2, "dp_ports": 1, "output": "hdmi1", "cec_enabled": True}
    xrandr = "HDMI-1 connected primary 3840x2160+0+0 3840x2160+0+0\nDP-1 disconnected\n"

    def fake_run(cmd: list[str], *, stdin: str = "", timeout: int = 15) -> tuple[int, str]:
        return (0, xrandr) if cmd == ["xrandr", "--query"] else (0, "")

    def which(name: str) -> str:
        return "/usr/bin/xrandr" if name == "xrandr" else ""

    with patch.object(tl, "_cfg", lambda: cfg), patch.object(tl, "_run", fake_run), \
         patch.object(tl.shutil, "which", which), patch.object(tl.os, "name", "posix"):
        det = tl.detect()
        assert det["backend"] == "xrandr" and det["count"] == 1
        assert det["displays"][0]["name"] == "HDMI-1"
        st = tl.link_state()
        assert st["output"] == "hdmi1" and len(st["ports"]) == 3
        assert st["ports"][0]["selected"] and st["ports"][0]["connected"] is True
        assert st["ports"][2]["selected"] is False and st["ports"][2]["connected"] is False
        assert st["hint"].startswith("HDMI carries") and st["cec"]["enabled"] is True
    print("  ok  display detection + full link state")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"\n{len(fns)}/{len(fns)} TV link tests passed")
