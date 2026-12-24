"""Every `agent.py <command>`, and starting the server itself (`agent.py` with no command).

`agent.py help` lists the commands by group. Each has a short name; the older names still work as
aliases (`agent.py master reset` = `agent.py master-code new`). Commands that only talk to the running
agent (pair, status, restart, log, update) load nothing but `server_config`, so they work without the
admin-only state files; the rest import `cli_admin`, which loads the server's state.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable, NamedTuple

from server_config import CFG, CONFIG_PATH, HERE, NAME, PORT


# ---------------------------------------------------------------------------- light commands

def print_pairing_words(digits: int = 0) -> None:
    def _fetch() -> str | None:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{PORT}/local/pairing", method="POST",
                                         data=json.dumps({"digits": digits}).encode() if digits else None)
            return json.loads(urllib.request.urlopen(req, timeout=5).read())["words"]
        except Exception:  # noqa: BLE001 - agent not answering yet
            return None

    words = _fetch()
    if words is None and os.name == "nt":
        # Agent isn't up: start the scheduled task and wait for it to answer (first boot is slow
        # while Windows scans the DLLs), so pairing works even from a fresh / stopped machine.
        print("  Agent isn't running yet - starting it...", flush=True)
        subprocess.run(["schtasks", "/Run", "/TN", "Homelab Agent"], capture_output=True, check=False)
        for _ in range(90):
            time.sleep(1)
            words = _fetch()
            if words:
                break
    if words is None:
        print(f"\n  The agent isn't answering on port {PORT}.")
        if os.name == "nt":
            print('  Start it and try again:  schtasks /Run /TN "Homelab Agent"   (or just reboot).\n')
        else:
            print("  Start it and try again:  sudo systemctl restart homelab-agent"
                  "   (logs: journalctl -u homelab-agent -f)\n")
        return
    if digits:
        print(f"\n  Pairing code for a handheld (valid 10 minutes, one use):\n\n      {words[:4]} {words[4:]}\n")
        print("  On the handheld: Ports -> Homelab Retro -> type the code with the D-pad keyboard.\n")
        return
    print(f"\n  Pairing words for the watch (valid 10 minutes):\n\n      {words}\n")
    print("  On the watch: Homelab -> Add server -> pick this server -> say the words.\n")


def pair_cmd(args: list[str]) -> int:
    # `pair --code` (2026-12-17): an 8-digit number for handhelds instead of five words
    print_pairing_words(8 if "--code" in args else 0)
    return 0


def status_cmd(args: list[str]) -> int:
    import service
    from version import __version__

    up = service.answering(PORT)
    print(f"Homelab agent '{NAME}' {__version__}: "
          + (f"running, answering on port {PORT}" if up else f"NOT answering on port {PORT}"))
    if not up:
        print("  Start / restart it with:  " + ("restart.bat  (or: agent.py restart, as Administrator)" if os.name == "nt"
                                                 else "./restart.sh  (or: sudo systemctl restart homelab-agent)"))
    return 0 if up else 1


def restart_cmd(args: list[str]) -> int:
    import service

    return 0 if service.restart(HERE, PORT) else 1


def update_cmd(args: list[str]) -> int:
    import server_update

    folder = args[1] if args[:1] == ["--from"] and len(args) > 1 else (args[0] if args and args[0] != "--from" else "")
    if not folder:
        print("usage: agent.py update --from <new release folder>   (or run update.bat / update.sh in it)")
        return 2
    try:
        new_agent = server_update.find_release(Path(folder))
    except server_update.UpdateError as e:
        print(e)
        return 1
    # Run the NEW release's updater: it knows what that release needs.
    return subprocess.call([sys.executable, str(new_agent / "server_update.py"), "--from", str(new_agent), "--to", str(HERE)])


def log_cmd(args: list[str]) -> int:
    """The newest lines of the agent's log: agent.log beside it (Windows, or started by hand), else the
    systemd journal."""
    n = int(args[0]) if args and args[0].isdigit() else 200
    log = next((p for p in (CONFIG_PATH.parent / "agent.log", HERE / "agent.log") if p.exists()), HERE / "agent.log")
    if os.name != "nt" and not log.exists():
        if shutil.which("journalctl"):
            return subprocess.call(["journalctl", "-u", "homelab-agent", "-n", str(n), "--no-pager"])
        print("No agent.log here and no systemd journal to read.")
        return 1
    try:
        with open(log, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400 * n))
            lines = f.read().decode("utf-8", "replace").splitlines()[-n:]
    except OSError as e:
        print(f"No log to show ({e}).")
        return 1
    print("\n".join(lines))
    return 0


def tunnel_service_cmd(args: list[str]) -> int:
    """What the "Homelab Tunnel" service runs (I2): the free quick tunnel to this agent, apart from the
    agent, so restarting the agent keeps the same address. Does nothing unless tunnel = "quick"."""
    import service

    mode = str(CFG.get("tunnel", "quick"))
    if mode != "quick":
        print(f'tunnel = "{mode}": the tunnel service has nothing to do.')
        return 0
    cmd = service.tunnel_command(HERE, PORT)
    if not Path(cmd[0]).exists():
        print("cloudflared not found - re-run the installer.")
        return 1
    print("Quick tunnel: " + " ".join(cmd[1:]), flush=True)
    if os.name != "nt":
        os.execv(cmd[0], cmd)  # cloudflared becomes the service's process
    return subprocess.call(cmd)


def integrations_import_cmd(args: list[str]) -> int:
    """`agent.py integrations-import <envfile>`: hook up Immich, qBittorrent, Paperless, AdGuard, Jellyfin, Home Assistant and
    Forgejo in one step from an env file (IMMICH_URL, IMMICH_API_KEY, QBIT_URL, QBIT_USER, QBIT_PASSWORD, PAPERLESS_URL,
    PAPERLESS_TOKEN, ADGUARD_URL, ADGUARD_USER, ADGUARD_PASSWORD, JELLYFIN_URL, JELLYFIN_API_KEY, HASS_URL, HASS_TOKEN,
    FORGEJO_URL, FORGEJO_TOKEN). Saved like the phone's Integrations screen does; the running server picks them up
    by itself. Secrets are never printed."""
    if not args:
        print("usage: agent.py integrations-import <envfile>   (e.g. ~/services/integrations.env)")
        return 1
    import integrations

    path = Path(os.path.expanduser(args[0]))
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        print(f"Can't read {path}: {e.strerror or e}")
        return 1
    result = integrations.import_env(integrations.Integrations(CONFIG_PATH.parent / "integrations.json"), text)
    if not result:
        print("Nothing to import: the file sets none of IMMICH_URL, QBIT_URL, PAPERLESS_URL, ADGUARD_URL, JELLYFIN_URL, HASS_URL, FORGEJO_URL.")
        return 1
    names = {"dns": "AdGuard Home", "immich": "Immich", "qbittorrent": "qBittorrent", "paperless": "Paperless-ngx", "jellyfin": "Jellyfin",
             "hass": "Home Assistant", "forgejo": "Forgejo", "radarr": "Radarr", "sonarr": "Sonarr",
             "lidarr": "Lidarr", "prowlarr": "Prowlarr", "mqtt": "MQTT broker", "ringmqtt": "ring-mqtt (RTSP)"}
    for kind, what in result.items():
        print(f"  {names.get(kind, kind):<14} {what}")
    return 0 if all(v == "saved" for v in result.values()) else 1


def help_cmd(args: list[str]) -> int:
    print("Homelab server commands:  agent.py <command> [...]    (no command = run the server)\n")
    for group in GROUPS:
        print(f"  {group}")
        for c in COMMANDS:
            if c.group == group:
                also = f"   (also: {', '.join(c.aliases)})" if c.aliases else ""
                print(f"    {(c.name + ' ' + c.usage).strip():<30} {c.help}{also}")
        print()
    print("Or run the menu: homelab.bat (Windows) / ./homelab.sh (Linux, macOS).")
    return 0


def _admin(name: str) -> Callable[[list[str]], int]:
    """A command from cli_admin, imported only when it runs (it loads the server's state files)."""
    def run(args: list[str]) -> int:
        import cli_admin

        return getattr(cli_admin, name)(args)
    return run


# ---------------------------------------------------------------------------- the command table

class Command(NamedTuple):
    group: str
    name: str
    usage: str
    help: str
    run: Callable[[list[str]], int]
    aliases: tuple[str, ...] = ()


GROUPS = ("Everyday", "Accounts and passwords", "Security", "Server")
COMMANDS = (
    Command("Everyday", "pair", "", "five pairing words for a new phone or watch (10 min, one use)", pair_cmd,
            ("words",)),
    Command("Everyday", "status", "", "is the server running and answering?", status_cmd),
    Command("Everyday", "restart", "", "restart the server and wait until it answers", restart_cmd),
    Command("Everyday", "log", "[lines]", "the newest lines of the server's log", log_cmd),
    Command("Everyday", "help", "", "this list", help_cmd, ("--help", "-h")),
    Command("Accounts and passwords", "accounts", "[list|add|rm ...]",
            "cloud accounts (no words = a guided menu)", _admin("accounts_cmd"), ("account", "profile")),
    Command("Accounts and passwords", "passwords", "", "one menu for every password", _admin("passwords_cmd")),
    Command("Accounts and passwords", "web-password", "[password] [--user name]", "the browser UI password and sign-in name (empty = UI off)",
            _admin("web_password_cmd"), ("webpassword",)),
    Command("Accounts and passwords", "pen-password", "", "the pen's home password", _admin("pen_password_cmd"),
            ("password",)),
    Command("Accounts and passwords", "master-code", "[new]", "is a master control code set / make a new one",
            _admin("master_cmd"), ("master",)),
    Command("Security", "lockdown", "[on|off]", "cut off every device but the managers / lift it",
            _admin("lockdown_cmd")),
    Command("Security", "enroll", "<device-id> [name]", "enrol a device by hand (prints its token once)",
            _admin("enroll_cmd")),
    Command("Security", "unblock", "[--list | <device>]", "let a device blocked after wrong passwords in again",
            _admin("unblock_cmd")),
    Command("Security", "ssh", "[enable|add|remove ...]", "SSH server and the keys that may log in",
            _admin("ssh_cmd")),
    Command("Server", "update", "--from <folder>", "update to a new release (keeps everything)", update_cmd),
    Command("Server", "tunnel", "[none|quick|https://..]", "how devices reach this PC away from home",
            _admin("tunnel_cmd")),
    Command("Server", "tunnel-service", "", "run the quick tunnel (what the Homelab Tunnel service runs)",
            tunnel_service_cmd),
    Command("Server", "rebuild-restore", "<rebuild-lists.json> [--apply] [--progress-only]",
            "put a new install back: manga, films, series, torrents and progress from a backup's rebuild list",
            lambda argv: __import__("rebuild_restore").main(argv)),
    Command("Server", "publish-app", "<app.apk> [...]", "offer a new phone / watch / Watch Finder APK",
            _admin("publish_cmd"), ("publish",)),
    Command("Server", "publish-firmware", "<board-firmware.zip> [...]", "offer a new card firmware to the T1000 Companion app",
            _admin("publish_firmware_cmd")),
    Command("Server", "mirror", "[plan|--verify]", "run the [[mirror]] copies now (plan = only list them)",
            _admin("mirror_cmd")),
    Command("Server", "unfreeze-drive", "[mount]", "clear a drive's write freeze after replacing it",
            _admin("thaw_cmd"), ("thaw",)),
    Command("Server", "export-fleet", "<file>", "save config/device-keys/security/tokens as one password-protected file",
            _admin("export_fleet_cmd")),
    Command("Server", "import-fleet", "<file>", "restore a fleet export onto this server (overwrites current identity)",
            _admin("import_fleet_cmd")),
    Command("Server", "export-migration", "<folder> [--skip ...]", "write identity + this server's own data to an external drive, to move to a new server",
            _admin("export_migration_cmd")),
    Command("Server", "import-migration", "<folder>", "bring in identity + data written by export-migration (run after install.sh on the new server)",
            _admin("import_migration_cmd")),
    Command("Server", "peer-offer", "[--hours N] [--save file] | --close | --status", "let another Homelab server on the local network copy this one for a few hours (prints the command to run there)",
            _admin("peer_offer_cmd")),
    Command("Server", "peer-sync", "<address> <code> [...]", "copy from another Homelab server directly over Wi-Fi/LAN - identity and/or data; run again to top up",
            _admin("peer_sync_cmd")),
    Command("Server", "spare-offer", "[--close]", "let a second computer keep a lasting copy of this server (prints the line to run there)",
            _admin("spare_offer_cmd")),
    Command("Server", "spare", "<address> <code> [--library books,music,movies]", "make THIS computer the spare of that server; it copies every 30 minutes",
            _admin("spare_cmd")),
    Command("Server", "spare-run", "", "on the spare: copy what is new now", _admin("spare_run_cmd")),
    Command("Server", "spare-take", "[--force]", "on the spare: take the main server's place (only when that one is off)", _admin("spare_take_cmd")),
    Command("Server", "spare-back", "", "on the spare: stop being in charge and copy again", _admin("spare_back_cmd")),
    Command("Server", "integrations-import", "<envfile>", "connect Immich, qBittorrent, Paperless and AdGuard from an env file (secrets never shown)",
            integrations_import_cmd),
    Command("Server", "export-seed", "<folder> [--skip ...]", "write EVERYTHING (identity, all state, data) plus its key into a folder, so a new machine needs nothing typed",
            _admin("export_seed_cmd")),
    Command("Server", "import-seed", "<folder>", "restore a folder written by export-seed onto this server, asking nothing",
            _admin("import_seed_cmd")),
)


def find(word: str) -> Command | None:
    return next((c for c in COMMANDS if word == c.name or word in c.aliases), None)


# ---------------------------------------------------------------------------- the server

def run_server(argv: list[str]) -> int:
    if argv[:1] == ["--log"] and len(argv) > 1:
        import service

        service.open_log(argv[1])
    import uvicorn

    # If the agent is already running (the Windows service / scheduled task), a second copy can't bind
    # the port and would crash instantly — which, when double-clicked, just flashes a window shut. Detect
    # it and explain, instead of crashing.
    host = str(CFG.get("host", "0.0.0.0"))
    with socket.socket() as probe:
        probe.settimeout(1)
        # (an IPv6 host cannot be asked for over this socket; this PC's own address answers for "::" too)
        if probe.connect_ex(("127.0.0.1" if host == "0.0.0.0" or ":" in host else host, PORT)) == 0:
            # review A8: anything listening counts here, so say what is known - the port is taken
            print(f"\nPort {PORT} is already in use - almost always the Homelab Agent service, already running.")
            print("You don't need to start it by hand. (If `agent.py status` says it is NOT running, another program")
            print(f"is using port {PORT}: close it, or set another port in config.toml.)")
            print("  • A menu of everything you can do:  homelab.bat / ./homelab.sh   (or: agent.py help)")
            print("  • Pairing words:                    agent.py pair")
            print("  • Restart the service:              agent.py restart   (or restart.bat / restart.sh)")
            if sys.stdin and sys.stdin.isatty():
                input("\nPress Enter to close…")
            return 0

    import server_app

    server_app.load_routes()
    # An OpenCode answer keeps running in its own service while this agent restarts. Reattach the poller
    # to any saved session so the phone keeps receiving the answer instead of getting "no such job".
    try:
        import routes_opencode

        n = routes_opencode.resume_jobs()
        if n:
            print(f"Reattached {n} OpenCode job(s) left by the previous agent process", flush=True)
    except Exception as e:  # noqa: BLE001 - never block startup on a recovery helper
        print(f"OpenCode jobs were not picked up again: {e}", flush=True)
    security = server_app.security
    # Create the master control code on first run (shown once), as the security brief asks.
    new_master = security.ensure_master()
    if new_master:
        print("=" * 56, flush=True)
        print(f"  MASTER CONTROL CODE (write it down NOW): {new_master}", flush=True)
        print("  Unlocks lockdown mode. It is NOT shown again.", flush=True)
        print("=" * 56, flush=True)
    if server_app.SECURITY_ENFORCE:
        print("Security enforcement: ON" + (" — LOCKDOWN ACTIVE" if security.locked else ""), flush=True)
    print(f"Homelab agent '{NAME}' on port {PORT}", flush=True)
    if server_app.web_ui.enabled:
        print("Browser UI: ON (open the tunnel address in a browser and sign in with the web password)", flush=True)
    # 2026-11-23 review: a restart used to take ~60 s (phone offline all that time). uvicorn waited without limit
    # for open connections (the phone's long-poll /v1/sync, live streams), then Python waited for every busy worker
    # thread. Now: 3 s for requests in flight, then exit at once - state is written synchronously as it changes,
    # nothing uses atexit, and the phone reconnects by itself.
    uvicorn.run(server_app.secure_app, host=host, port=PORT,
                server_header=False, date_header=False, log_level="warning", timeout_graceful_shutdown=3)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def main(argv: list[str]) -> int:
    if not argv or argv[0] == "--log":
        return run_server(argv)
    cmd = find(argv[0])
    if cmd is None:
        print(f"Unknown command: {argv[0]}\n")
        help_cmd([])
        return 2
    return cmd.run(argv[1:])
