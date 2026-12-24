"""Homelab Watch agent: lets a Wear OS watch and an Android phone monitor and control this PC.

  * live stats: CPU, RAM, disks, temperature, network, uptime, top processes
  * Docker: list containers, start / stop / restart, logs, per-container stats
  * your web apps: health and response time (configured + auto-found from Docker ports)
  * your actions: buttons for scripts and programs listed in config.toml (nothing else runs)
  * power: sleep, restart, shut down; the watch wakes the server with Wake-on-LAN
  * ask Claude: Claude Code on this server, with approvals on the watch
  * alerts: container down / unhealthy, app down, disk or temperature high, job finished

All traffic is end-to-end encrypted (see secure.py). Reachable on the home Wi-Fi
directly, and from anywhere through a Cloudflare tunnel the agent starts itself.

`python agent.py` runs the server; `python agent.py <command>` runs a command (`agent.py help` lists
them, `cli.py` holds them). Where the code lives:

  server_config.py   config.toml and where the agent keeps its files
  host_monitor.py    what the PC is doing (stats, Docker, apps, disks, services, network...)
  ask_claude.py      Claude Code on this PC / the Claude-watch bridge
  server_app.py      the FastAPI app, security, alerts, tunnel, web UI and the encrypted gate
  routes_*.py        the API, one file per area (manager, cloud, status, find watch...)
  cli.py, cli_admin.py   the commands
"""

from __future__ import annotations

import sys
from pathlib import Path

if __name__ == "__main__":
    # First, before any library: a server update that keeps failing to start is rolled back (N1).
    if not sys.argv[1:] or sys.argv[1] == "--log":
        import server_update

        server_update.boot_guard(Path(__file__).resolve().parent)

        import server_care   # 2026-12-19: after 3 failed starts only the basics are loaded

        server_care.starting()

    import cli

    sys.exit(cli.main(sys.argv[1:]))
