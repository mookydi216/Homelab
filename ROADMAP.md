
# Owner's wish list, 2026-10-20
**Status after 2.4.27:** everything below is built except: the VPN (dropped by the owner), the watch voice-memo recorder, the Wear OS tile, the assistant microphone and the ESP32 sketch (skipped for now), and the screen "Connection lost" bug (parked). The 2026-10-20 batch (Ollama/PC link, Wake-on-LAN, MQTT, Jellyfin/Pi-hole, docker sandbox, restore test, SMART attributes, phone location) has not been tried on real hardware yet.
Hardware notes: Homelab server = Linux, 16 GB RAM, Core i5-7500U (keep light). Gaming PC = RTX 5070 12 GB + 48 GB RAM, will run 24/7 for now (make optional later), runs a Qwen 3.5/3.6 27B model for complex work and can host the small models on CPU. All AI models optional/toggleable.

**A. Two-server / AI**
- Connect 2 servers: main homelab (Linux) linked to the gaming PC for heavy jobs and a local AI model; gaming PC optional.
- Offline home-assistant model: voice via phone (voice detection) or ESP32; controls lights, answers questions.
- Auto-tag media with a small CPU vision model (sunset, dog, receipt); photo search by date range, GPS map view, optional offline content labels.
- New permission toggles: see the PC, see watch location, cloud-only access, local-AI-only access, etc.

**B. Security**
- Session-stealing anomaly detection (browser fingerprint, TLS cipher fingerprint, ASN shift -> invalidate token).
- Duress passcode at login -> defense/emergency mode.
- Phone location + lost mode (findable via watch or other manager device; managers/consenting phones only; per-device toggle).
- Send-only cookie account: send files only, max 1 GB, antivirus first; anything beyond pdf/word/text/simple safe types needs manager approval.
- Route phone Wi-Fi traffic through the server (VPN + blocker).

**C. Monitoring / storage**
- Container dependency map (DB -> API -> frontend) suppressing cascading alerts.
- Historical host metrics (CPU/RAM/disk IO/network, 7/30 days) in phone + web.
- SMART delta-velocity anomaly forecasting.
- Bit-rot sentinel: periodic checksum audit of cold storage, alert with suggested options.
- Backup restore simulator: boot a test container from the latest backup.

**D. Integrations**
- Jellyfin etc. connected to Homelab; Pi-hole/AdGuard dashboard; MQTT smart-home module; Google-Home-like smart-light controller (server + app).

**E. Phone / watch / web**
- Clipboard tunnel (phone/watch/agent, inside the AES-GCM envelope).
- Watch audio memos -> agent -> transcribed markdown in the notes folder.
- Wear OS tile.
- Peer-to-peer LAN sync bypass (raw local sockets when on the same Wi-Fi).
- Web terminal (F9c) resilience to dropped WebSocket/SSE through tunnels; ephemeral sandbox containers from the web UI.
- Separate GitHub repo for the watch locator alone (same base as the server).
- **(2026-11-08) Full file manager + search, phone app and web UI, manager-only**: browse/search every
  folder the agent can see (not just the cloud/library areas already exposed), not started.
