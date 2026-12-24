# Tailscale with Homelab

Homelab already worked with Tailscale as the *only* away address (`tunnel = "https://pc.your-tailnet.ts.net"`).  It is now a **second route that
sits next to the tunnel**, so you can keep the free Cloudflare quick tunnel as a fallback and still get a private, fast path when Tailscale is running on the phone.

**Order the phone tries:** home Wi-Fi -> **Tailscale** -> tunnel.  A dead Tailscale address (VPN off) is skipped for a minute at a time, so it never slows normal use.

## Set it up
1. Install Tailscale on the PC and on the phone, same tailnet (tag the PC, see below, if you use ACLs).
2. In `agent/config.toml` add `tailscale_url = "auto"` (the agent asks the local `tailscale` for this PC's MagicDNS name and uses `http://<name>:8791`),
   or give an address yourself, e.g. `tailscale_url = "http://mypc.your-tailnet.ts.net:8791"`.  Restart the agent.
3. On the phone: **Reconnect / Refresh connection** (or pair again).  Base -> the server card now shows a `Tailscale:` line.
Leave it out and nothing changes.

## Notes
* Everything the apps send is already sealed by the app's own encrypted channel; Tailscale is an additional private network path, not a replacement for that.
* `tunnel = "none"` + Tailscale is a valid "no public address at all" setup.  Features that need a public link for people **without** the app (share links, the browser web UI for other people) still need the tunnel.
* Do not use Tailscale Funnel for the agent unless you mean to publish it to the internet.
* Suggested ACL tags: `tag:homelab` for the PC, `tag:mediabox` for the media box (see the media box docs) - allow `autogroup:member` -> `tag:homelab:8791`.
* Agent code: `agent/tailscale.py` (`resolve`, `is_tailnet_ip`), `agent/test_tailscale.py`; the address rides along in the pairing answer and `/v1/tunnel` as `ts`.
  Phone: `Server.tsUrl`, `Api.routed()` in `Core.kt`.
