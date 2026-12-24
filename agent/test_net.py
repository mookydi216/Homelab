"""/v1/net building (routes_net.build): LAN > Tailscale > tunnel addresses per app.

Run: python test_net.py   (or pytest)
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "T"\ntoken = "tok"\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"), HOMELAB_SECURITY=str(TMP / "s.json"),
                  HOMELAB_PROFILES=str(TMP / "p.json"), HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")


def test_build_with_and_without_tailscale() -> None:
    import routes_net
    import server_app

    server_app.load_routes()
    up = {"running": True, "state": "Running", "ip": "100.70.1.2", "ip6": "", "name": "homeserver.tail1.ts.net", "login_url": ""}
    o = routes_net.build("192.168.1.150", up, "https://example.com", 8791)
    assert o["prefer_big"] == ["lan", "tailscale", "tunnel"]
    assert o["lan"]["url"] == "http://192.168.1.150:8791" and o["tailscale"]["url"] == "http://100.70.1.2:8791"
    assert o["services"]["jellyfin"]["tailscale"].endswith(":8096") and o["services"]["immich"]["lan"].startswith("http://192.168.1.150:")
    off = routes_net.build("192.168.1.150", {"running": False, "state": "NeedsLogin", "login_url": "https://login.tailscale.com/a/x"}, "", 8791)
    assert off["tailscale"]["url"] == "" and off["services"]["jellyfin"]["tailscale"] == "" and off["tailscale"]["login_url"]
    paths = {getattr(r, "path", "") for r in server_app.app.routes}
    assert {"/v1/net", "/v1/arr", "/v1/arr/{name}/add", "/v1/ringcam", "/v1/ringcam/clip/{cam}/{name}"} <= paths


if __name__ == "__main__":
    test_build_with_and_without_tailscale()
    print("  ok  test_build_with_and_without_tailscale\n\n1/1 net tests passed")
