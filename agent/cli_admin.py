"""`agent.py` commands that change the server's state files (accounts, passwords, master code...).
They run as Administrator / root on an installed server.
"""

from __future__ import annotations

import re
import secrets
import shutil
import sys
import time
from pathlib import Path

import apps as apps_mod
import fleet_export
import migrate_pack
import peer_sync
import seed_pack
import profiles as profiles_mod
import security as security_mod
import service
import webui_server

from server_config import CFG, CONFIG_PATH, HERE, PORT, PROFILES_PATH, SECURITY_PATH, WEB_KEY_PATH, set_config_value
import host_monitor
import server_app
from host_monitor import access, ssh_keys
from server_app import app_store, cloud, profiles, security
from routes_ssh import _ssh_enable_server, _ssh_server_status


def _hidden(prompt: str) -> str:
    """Read a password without echo; from a pipe (scripts, tests) read the line as is. Windows'
    getpass reads the console itself, so piped input would otherwise hang."""
    if not (sys.stdin and sys.stdin.isatty()):
        print(prompt, end="", flush=True)
        line = sys.stdin.readline() if sys.stdin else ""
        if not line:   # the pipe is empty: that is not a blank password, and asking again would never end
            print("\nNo password was given.")
            sys.exit(1)
        return line.rstrip("\r\n")
    import getpass

    return getpass.getpass(prompt)


def set_home_password() -> None:
    pw = _hidden("New home password for the pen client: ")
    if pw != _hidden("Repeat: "):
        print("They didn't match."); sys.exit(1)
    if not pw:
        print("A password is needed."); sys.exit(1)
    access.set_password(pw)
    print("Home password set. The pen now needs the password, its enrolled key, and your "
          "phone/watch approval to connect.")


def set_web_password(value: str | None = None, user: str | None = None) -> None:
    """Set/clear the browser UI password and the manager's sign-in name (empty password = UI off)."""
    pw = value
    if pw is None:
        pw = _hidden("New web UI password (blank to disable the browser UI): ")
        if pw and pw != _hidden("Repeat: "):
            print("They didn't match."); sys.exit(1)
    if pw and user is None and value is None:
        cur = webui_server.stored_user(WEB_KEY_PATH)
        user = input(f"Username for the browser sign-in [{cur}]: ").strip() or None
    webui_server.store_password(WEB_KEY_PATH, pw, user)
    if re.search(r'(?m)^\s*web_password\s*=\s*"[^"]', CONFIG_PATH.read_text(encoding="utf-8") if CONFIG_PATH.exists() else ""):
        set_config_value("web_password", "")  # never keep the password itself in config.toml
    if pw:
        try:
            profiles.ensure_owner(webui_server.stored_user(WEB_KEY_PATH), pw)  # your personal cloud, same login
        except ValueError:
            pass
        print(f"Web UI password set. Sign in with username '{webui_server.stored_user(WEB_KEY_PATH)}'.")
    else:
        print("Web UI disabled.")


def _parse_size(text: str) -> int:
    """'10' / '10GB' -> bytes (GB when no unit), '500MB', '1.5TB'; '0' / 'unlimited' / '' -> 0."""
    t = text.strip().lower().replace(" ", "")
    if t in ("", "0", "unlimited", "none", "no"):
        return 0
    m = re.fullmatch(r"([0-9]*\.?[0-9]+)(tb|gb|mb|kb|t|g|m|k)?b?", t)
    if not m:
        raise ValueError(f"not a size: {text!r} (examples: 10, 10GB, 500MB, 0 = unlimited)")
    mult = {"t": 2**40, "g": 2**30, "m": 2**20, "k": 2**10}[(m.group(2) or "g")[0]]
    return int(float(m.group(1)) * mult)


def _fmt_size(n: int, zero: str = "unlimited") -> str:
    if not n:
        return zero
    for unit, size in (("TB", 2**40), ("GB", 2**30), ("MB", 2**20)):
        if n >= size:
            return f"{n / size:.1f}".rstrip("0").rstrip(".") + f" {unit}"
    return f"{n} bytes"


def _ask_password(name: str) -> str:
    while True:
        pw = _hidden(f"  Password for '{name}' (typing is hidden): ")
        if not pw:
            print("  A password is needed.")
        elif pw != _hidden("  Repeat it: "):
            print("  They didn't match - try again.")
        else:
            return pw


def _ask_perms(current: list[str] | None = None) -> list[str]:
    print("  What may this account use?")
    print("    1) Cloud + photos   (files, auto-sync, gallery, photo editor)   [default]")
    print("    2) Family           (cloud + photos + module buttons)")
    print("    3) Viewer           (only sees the shared module tiles)")
    print("    4) Choose one by one")
    pick = input("  Choice [1]: ").strip() or "1"
    if pick in ("1", "2", "3"):
        return profiles_mod.PRESETS[{"1": "cloud", "2": "family", "3": "viewer"}[pick]]
    chosen = []
    for perm, what in profiles_mod.PERMISSION_INFO.items():
        default = perm in (current or ["view", "cloud", "media"])
        ans = input(f"    {perm:<8} {what}? [{'Y/n' if default else 'y/N'}] ").strip().lower()
        if (ans or ("y" if default else "n")).startswith("y"):
            chosen.append(perm)
    return chosen or ["view"]


def _print_accounts() -> None:
    rows = profiles.list()
    if not rows:
        print("  No accounts yet.")
    for row in rows:
        print(f"  {row['name']:<20} {', '.join(row['perms']):<34} "
              f"{_fmt_size(row['used'], '0 MB')} used of {_fmt_size(row['quota'])}")


def _forget_albums(name: str) -> None:
    """A deleted account's albums go, and it leaves everyone else's (F4)."""
    import albums as albums_mod
    albums_mod.Albums(CONFIG_PATH.parent / "albums.json").forget_account(name)


def _account_menu(c: str) -> None:
    """One choice from the guided menu."""
    if c == "a":
        name = profiles_mod.check_name(input("  Name (e.g. anna): "))
        if profiles.exists(name):
            print("  That name is taken."); return
        pw = _ask_password(name)
        perms = _ask_perms()
        quota = _parse_size(input("  Storage limit in GB (Enter = unlimited): "))
        profiles.create(name, pw, perms=perms, quota_bytes=quota)
        print(f"  Created '{name}'. On the phone: Cloud -> Sign in -> '{name}' + its password.")
        return
    if c not in "pswd":
        return
    name = input("  Which account? ").strip()
    if not profiles.exists(name):
        print("  No such account."); return
    if c == "p":
        profiles.set_perms(name, _ask_perms(profiles.perms(name))); print("  Saved.")
    elif c == "s":
        profiles.set_quota(name, _parse_size(input("  New limit in GB (0 = unlimited): "))); print("  Saved.")
    elif c == "w":
        profiles.set_password(name, _ask_password(name)); print("  Password changed.")
    elif c == "d":
        if input(f"  Delete '{name}'? Type its name to confirm: ").strip() != name:
            print("  Not deleted."); return
        files = input("  Also delete its cloud files? [y/N] ").strip().lower().startswith("y")
        profiles.remove(name)
        _forget_albums(name)
        if files:
            cloud.remove_profile(name)
        print("  Deleted" + (" with its files." if files else " (its files are kept on this PC)."))


def account_cli(args: list[str]) -> int:
    """`agent.py account` (a guided menu) and `agent.py profile <command>` (one-liners for scripts)."""
    sub = args[0] if args else ""
    try:
        if sub == "":
            print("\nHomelab accounts - each one gets its own private cloud and photo library.")
            print("(You can do all of this from the phone app too: Command -> Manager -> Accounts.)")
            while True:
                print()
                _print_accounts()
                print("\n  a) add an account   p) permissions   s) storage limit   w) new password   d) delete   q) quit")
                c = input("  > ").strip().lower()[:1]
                if c in ("q", ""):
                    return 0
                try:
                    _account_menu(c)
                except (ValueError, KeyError) as e:   # a typo in a name or a size: say so, stay in the menu
                    print(f"  {str(e).strip(chr(39))}")
        if sub == "list":
            _print_accounts()
        elif sub == "add" and len(args) > 1:
            name = profiles_mod.check_name(args[1])
            if profiles.exists(name):
                print(f"An account '{name}' already exists."); return 1
            rest = args[2:]
            quota = 0
            if "--quota" in rest:
                i = rest.index("--quota")
                quota = _parse_size(rest[i + 1] if i + 1 < len(rest) else "")
                rest = rest[:i] + rest[i + 2:]
            perms = profiles_mod.PRESETS[rest[0]] if len(rest) == 1 and rest[0] in profiles_mod.PRESETS else rest
            profiles.create(name, _ask_password(name), perms=perms or profiles_mod.PRESETS["cloud"], quota_bytes=quota)
            print(f"Created '{name}' with: {', '.join(profiles.perms(name))} (storage: {_fmt_size(quota)})")
        elif sub in ("rm", "remove", "delete") and len(args) > 1:
            if not profiles.exists(args[1]):
                print(f"No account '{args[1]}'."); return 1
            profiles.remove(args[1])
            _forget_albums(args[1])
            if "--files" in args:
                cloud.remove_profile(args[1])
            print(f"Removed '{args[1]}'" + (" and its files." if "--files" in args else " (its files are kept)."))
        elif sub == "perms" and len(args) > 2:
            perms = profiles_mod.PRESETS[args[2]] if len(args) == 3 and args[2] in profiles_mod.PRESETS else args[2:]
            profiles.set_perms(args[1], perms)
            print(f"'{args[1]}' may now use: {', '.join(profiles.perms(args[1]))}")
        elif sub == "quota" and len(args) > 2:
            profiles.set_quota(args[1], _parse_size(args[2]))
            print(f"'{args[1]}' storage limit: {_fmt_size(_parse_size(args[2]))}")
        elif sub == "password" and len(args) > 1:
            profiles.set_password(args[1], _ask_password(args[1]))
            print("Password changed.")
        else:
            print("usage:\n"
                  "  agent.py account                                 guided menu (add, change, delete)\n"
                  "  agent.py profile list\n"
                  "  agent.py profile add <name> [cloud|family|viewer|<perm> ...] [--quota 10GB]\n"
                  "  agent.py profile perms <name> <cloud|family|viewer|<perm> ...>\n"
                  "  agent.py profile quota <name> <10GB | 500MB | 0 = unlimited>\n"
                  "  agent.py profile password <name>\n"
                  "  agent.py profile rm <name> [--files]              --files also deletes its cloud files\n"
                  f"permissions: {', '.join(profiles_mod.PERMISSIONS)}")
            return 2
    except (ValueError, KeyError) as e:
        print(f"Error: {str(e).strip(chr(39))}")
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
    return 0


def new_master_code() -> str:
    code = "".join(secrets.choice("0123456789") for _ in range(security_mod.MASTER_DIGITS))
    security.set_master(code)
    return code


def passwords_cli() -> int:
    """`agent.py passwords`: one menu to set new passwords without reinstalling. A running agent uses
    each new password at once, and the old one stops working."""
    print("\nNew passwords for this server (typing is hidden). Your phone can change the web UI and pen")
    print("passwords too: Manager -> Passwords.")
    try:
        while True:
            print(f"\n  1) Web UI password        ({'set' if WEB_KEY_PATH.exists() else 'off'})")
            print(f"  2) Pen home password      ({'set' if access.has_password else 'not set'})")
            print("  3) An account's password")
            print("  4) New master control code")
            print("  q) Done")
            c = input("  > ").strip().lower()[:1]
            if c in ("q", ""):
                return 0
            if c == "1":
                pw = _ask_password("the web UI") if input("  Turn the web UI off instead? [y/N] ").strip().lower() != "y" else ""
                set_web_password(pw)
                security.log("password", "web UI password " + ("changed" if pw else "removed") + " on the PC")
            elif c == "2":
                access.set_password(_ask_password("the pen (home password)"))
                security.log("password", "pen home password changed on the PC")
                print("  Pen home password changed. Pens must connect again with the new one.")
            elif c == "3":
                _print_accounts()
                name = input("  Which account? ").strip()
                if not profiles.exists(name):
                    print("  No such account."); continue
                profiles.set_password(name, _ask_password(name))
                print("  Password changed.")
            elif c == "4":
                if input("  Make a NEW master control code? The current one stops working. [y/N] ").strip().lower() == "y":
                    print(f"\n  New master control code: {new_master_code()}\n  Write it down now.")
    except (KeyboardInterrupt, EOFError):
        print()
    return 0


# ---------------------------------------------------------------------------- the commands
# Each takes the words after the command name and returns the exit code.

def pen_password_cmd(args: list[str]) -> int:
    set_home_password()
    return 0


def web_password_cmd(args: list[str]) -> int:
    user = None
    if "--user" in args:
        i = args.index("--user")
        user = args[i + 1] if i + 1 < len(args) else None
        args = args[:i] + args[i + 2:]
    set_web_password(args[0] if args else None, user)
    return 0


def passwords_cmd(args: list[str]) -> int:
    return passwords_cli()


def accounts_cmd(args: list[str]) -> int:
    return account_cli(args)


def publish_cmd(args: list[str]) -> int:
    if not args:
        print("usage: agent.py publish-app <app.apk> [...]   (phone, watch or Watch Finder APK)")
        return 2
    for f in args:
        try:
            r = app_store.publish(f)
            print(f"Published {r['app']} {r['version_name']} (code {r['version_code']}) -> {r['path']}")
        except (OSError, apps_mod.ApkError) as e:
            print(f"{f}: {e}")
            return 1
    return 0


def publish_firmware_cmd(args: list[str]) -> int:
    import firmware_store
    if not args:
        print("usage: agent.py publish-firmware <board>-firmware-...zip [...]   (offered to the T1000 Companion app)")
        return 2
    store = firmware_store.FirmwareStore(HERE / "apps" / "firmware")
    for f in args:
        try:
            r = store.publish(f)
            print(f"Published firmware {r['board']} {r['version']} -> {r['path']}")
        except (OSError, firmware_store.FirmwareError) as e:
            print(f"{f}: {e}")
            return 1
    return 0


def lockdown_cmd(args: list[str]) -> int:
    sub = args[0] if args else "status"
    if sub in ("enter", "on"):
        security.enter_lockdown("server command"); print("Lockdown is now ON.")
    elif sub in ("lift", "off"):
        security.server_lift(); print("Lockdown lifted.")
    else:
        info = security.lockdown_info()
        print("Lockdown: " + (f"ON — {info['reason']}" if info["on"] else "off"))
    return 0


def master_cmd(args: list[str]) -> int:
    if args[:1] in (["reset"], ["new"]):
        new = new_master_code()
        print(f"New master control code: {new}\nWrite it down. It works at once; the old code no longer does.")
    else:
        print("Master control code is " + ("set — run `agent.py master-code new` to get a new one you can record."
              if security.has_master else "NOT set yet — run: agent.py master-code new"))
    return 0


def enroll_cmd(args: list[str]) -> int:
    did = args[0] if args else ""
    if not did:
        print("usage: agent.py enroll <device-id> [name]")
        return 2
    tok = security.enroll_device(did, args[1] if len(args) > 1 else "")
    print(f"Enrolled '{security.device(did)['name']}' as {security.device(did)['role']}.\n"
          f"Device token: {tok}\nGive it to that device — it is not shown again.")
    return 0


def mirror_cmd(args: list[str]) -> int:
    mirror = host_monitor.mirror
    if args[:1] == ["plan"]:
        plan = mirror.plan()
        for src, dst in plan:
            print(f"{src}  ->  {dst}")
        print(f"{len(plan)} file(s) would copy" if mirror.pairs else "No [[mirror]] pairs configured in config.toml.")
    else:
        r = mirror.run(verify="--verify" in args)
        print(f"Copied {r['copied']} file(s), {r['bytes']} bytes; removed {r['removed']}; errors: {len(r['errors'])}")
        for e in r["errors"][:10]:
            print("  ", e)
    return 0


def thaw_cmd(args: list[str]) -> int:
    host_monitor.drive_guard.thaw(args[0] if args else None)
    print("Write-freeze cleared (do this only after the drive is replaced/checked).")
    return 0


def ssh_cmd(args: list[str]) -> int:
    sub = args[0] if args else "status"
    if sub in ("enable", "on"):
        r = _ssh_enable_server()
        print(("OpenSSH Server enabled." if r["ok"] else "Could not enable SSH:") + " " + r.get("detail", ""))
    elif sub == "add" and len(args) > 2:
        try:
            e = ssh_keys.add(args[1], " ".join(args[2:]))
            print(f"Added key '{e['name']}' ({e['fp']}).")
        except ValueError as e:
            print("Rejected:", e)
    elif sub in ("on-key", "off-key", "remove") and len(args) > 1:
        try:
            if sub == "remove":
                ssh_keys.remove(args[1])
            else:
                ssh_keys.set_enabled(args[1], sub == "on-key")
            print("Done.")
        except (KeyError, ValueError) as e:
            print("No such key:", e)
            return 1
    else:
        st = _ssh_server_status()
        print(f"OpenSSH Server: installed={st['installed']} running={st['running']} port={st['port']}")
        for k in ssh_keys.list():
            print(f"  {k['id']}  {k['name']:<20} {k['type']:<14} {k['fp']} {'on' if k['enabled'] else 'OFF'}")
        if not (sys.stdin and sys.stdin.isatty()):
            print("Add a key:  agent.py ssh add <name> <public-key…>   Enable the server:  agent.py ssh enable\n"
                  "A key off / on / removed:  agent.py ssh off-key|on-key|remove <id>")
            return 0
        # From the menu: offer the usual changes instead of making people type the sub-commands.
        try:
            c = input("\n  e) Enable the SSH server   a) Add a key   o) Key off/on   r) Remove a key   Enter) Back\n  > ")
            c = c.strip().lower()[:1]
            if c == "e":
                return ssh_cmd(["enable"])
            if c == "a":
                name = input("  A name for the key (e.g. phone): ").strip()
                key = input("  Paste the public key (ssh-ed25519 AAAA... or ssh-rsa ...): ").strip()
                return ssh_cmd(["add", name or "key", key])
            if c in ("o", "r"):
                kid = input("  Key id (the first column above): ").strip()
                k = next((k for k in ssh_keys.list() if k["id"] == kid), None)
                if k is None:
                    print("  No such key."); return 1
                return ssh_cmd(["remove" if c == "r" else ("off-key" if k["enabled"] else "on-key"), kid])
        except (KeyboardInterrupt, EOFError):
            print()
    return 0


TUNNEL_CHOICES = ("none", "quick", "named")


def tunnel_cmd(args: list[str]) -> int:
    """How phones, watches and pens reach this PC away from home (same choices as the installers).
    `agent.py tunnel` asks; `agent.py tunnel none|quick|https://…` sets it straight away."""
    cur = str(CFG.get("tunnel", "quick"))
    try:
        addr = (CONFIG_PATH.parent / "tunnel-url.txt").read_text(encoding="utf-8").strip()
    except OSError:
        addr = ""
    print(f"\nAway from home: {cur}" + (f"   (address now: {addr})" if addr and cur != "none" else ""))
    if args:
        choice = args[0]
        if choice not in TUNNEL_CHOICES[:2] and not choice.startswith("https://"):
            print("usage: agent.py tunnel [none | quick | https://your.fixed.address]")
            return 2
        set_config_value("tunnel", choice.rstrip("/"))
    else:
        print("  1) Home Wi-Fi only")
        print("  2) Your own permanent domain via a Cloudflare named tunnel")
        print("  3) Tailscale or another fixed https:// address")
        print("  4) Free Cloudflare quick tunnel (address changes on restart)")
        try:
            c = input("  Choose [1-4] (Enter = keep it): ").strip()
            if c == "1":
                set_config_value("tunnel", "none")
            elif c == "2":
                print("  In Cloudflare: Zero Trust -> Networks -> Tunnels -> Create a tunnel (cloudflared),")
                print(f"  add a public hostname pointing to http://localhost:{PORT}, then paste below.")
                domain = input("  Your domain (e.g. homelab.example.com): ").strip()
                domain = domain.removeprefix("https://").rstrip("/")
                token = input("  Cloudflare tunnel token (eyJ...): ").strip()
                if not domain or not token:
                    print("  Both are needed - nothing changed."); return 1
                set_config_value("tunnel", "named")
                set_config_value("tunnel_token", token)
                set_config_value("public_url", f"https://{domain}")
            elif c == "3":
                url = input("  The address (https://...): ").strip().rstrip("/")
                if not url.startswith("https://"):
                    print("  It must start with https:// - nothing changed."); return 1
                set_config_value("tunnel", url)
            elif c == "4":
                set_config_value("tunnel", "quick")
            else:
                print("  Kept."); return 0
        except (KeyboardInterrupt, EOFError):
            print(); return 0
    print("Saved. The agent uses it after a restart.")
    if service.tunnel_service_installed():
        service.restart_tunnel_service()  # it runs cloudflared only while the tunnel is "quick"
    try:
        again = input("Restart the agent now? [Y/n] ").strip().lower() if sys.stdin and sys.stdin.isatty() else "n"
    except EOFError:
        again = "n"
    if again in ("", "y", "yes"):
        return 0 if service.restart(HERE, PORT) else 1
    print("Restart later with: agent.py restart")
    return 0


def unblock_cmd(args: list[str]) -> int:
    """`agent.py unblock [--list | <device>]`: devices blocked after too many wrong passwords (I4).
    <device> is its id (the first characters are enough) or its name."""
    blocked = security.blocked()
    if not args or args[0] == "--list":
        if not blocked:
            print("No device is blocked.")
            return 0
        for b in blocked:
            why = "account passwords" if b["why"] == "signin" else "master codes"
            print(f"  {b['id'][:12]}  {b['name'] or '(no name)':<20} too many wrong {why}, "
                  f"since {time.strftime('%Y-%m-%d %H:%M', time.localtime(b['since']))}")
        if args or not (sys.stdin and sys.stdin.isatty()):
            print("Unblock one:  agent.py unblock <id or name>")
            return 0
        try:
            pick = input("\n  Unblock which one (id or name; Enter = none)? ").strip()
        except (KeyboardInterrupt, EOFError):
            print(); return 0
        if not pick:
            return 0
        args = [pick]
    want = args[0].lower()
    hits = [b for b in blocked if b["id"].lower().startswith(want) or b["name"].lower() == want]
    if len(hits) != 1:
        print("No blocked device matches that." if not hits else "More than one matches - give more of the id.")
        return 1
    security.unblock(hits[0]["id"])
    print(f"Unblocked {hits[0]['name'] or hits[0]['id'][:12]}. It can sign in again.")
    return 0


# ---------------------------------------------------------------------------- fleet export/import (L)

_FLEET_PATHS = {
    "config.toml": CONFIG_PATH, "device-keys.json": server_app.DEVICE_KEYS_PATH,
    "security.json": SECURITY_PATH, "profiles.json": PROFILES_PATH, "web-password.json": WEB_KEY_PATH,
    "finder-token.txt": server_app.FINDER_TOKEN_PATH, "pen-token.txt": server_app.PEN_TOKEN_PATH,
    "desktop-token.txt": server_app.DESKTOP_TOKEN_PATH, "reader-token.txt": server_app.READER_TOKEN_PATH,
    "mesh-token.txt": server_app.MESH_TOKEN_PATH,
}


def _write_identity(files: dict[str, bytes]) -> list[str]:
    """Puts another server's identity files in place, readable by the owner only. Returns their names."""
    written = []
    for name, data in files.items():
        target = _FLEET_PATHS.get(name)
        if target is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        server_app.protect_secret(target)
        written.append(name)
    return written


def export_fleet_cmd(args: list[str]) -> int:
    """`agent.py export-fleet <file>`: everything a paired device needs to recognize a new PC as
    this one, as one password-protected file. Never the ROM library, cloud files, photos or books
    - those are content to copy or re-sync separately, not fleet identity."""
    if not args:
        print("usage: agent.py export-fleet <output-file>")
        return 1
    out = Path(args[0])
    pw = _hidden("Password to protect this export: ")
    if not pw:
        print("A password is required - this file holds device keys and security state in the clear otherwise.")
        return 1
    if pw != _hidden("Repeat: "):
        print("They didn't match.")
        return 1
    included = fleet_export.export_bundle(_FLEET_PATHS, out, pw)
    print(f"Wrote {out} ({len(included)} file(s)): {', '.join(sorted(included))}")
    print("Keep this file and its password somewhere safe - together they let every already-paired")
    print("device recognize a new PC as this one. Losing the password makes the file unreadable; it")
    print("is not recoverable, by design.")
    return 0


def import_fleet_cmd(args: list[str]) -> int:
    """`agent.py import-fleet <file>`: restores a fleet export onto THIS server, overwriting its
    current config/device-keys/security/profiles/tokens. Meant for a fresh install being set up as
    a replacement for an old PC, not for merging two servers' state."""
    if not args:
        print("usage: agent.py import-fleet <file>")
        return 1
    in_file = Path(args[0])
    if not in_file.is_file():
        print(f"{in_file} not found.")
        return 1
    pw = _hidden("Password for this export: ")
    try:
        files = fleet_export.import_bundle(in_file, pw)
    except ValueError as e:
        print(str(e))
        return 1
    print(f"This export has {len(files)} file(s): {', '.join(sorted(files))}")
    print("Importing OVERWRITES this server's current config, device keys, security state, profiles")
    print("and tokens with the ones from the export. This server's own current pairings are replaced,")
    print("not merged - devices paired only with THIS server since the export will need to pair again.")
    try:
        ok = input("Type YES to continue: ").strip() == "YES"
    except (KeyboardInterrupt, EOFError):
        print()
        ok = False
    if not ok:
        print("Cancelled - nothing was changed.")
        return 1
    written = _write_identity(files)
    print(f"Restored {len(written)} file(s): {', '.join(sorted(written))}")
    print("Restart the agent now (agent.py restart) so it picks up the restored identity.")
    return 0


# ---------------------------------------------------------------------------- full-server migration
# (owner request, 2026-11-10: moving everything to a new Linux server through an external drive)

def export_migration_cmd(args: list[str]) -> int:
    """`agent.py export-migration <folder> [--skip name,name]`: run on the OLD server. `<folder>` is
    the external drive (or any folder) to write to - safe to point at the same drive more than once,
    it only copies what's new or changed. Writes the fleet-identity export plus this server's own
    local data (cloud, notes, the mesh database, cached reading plans, the retro library) - never the
    movies/music/books library folders, see migrate_pack.py's own docstring for why."""
    if not args:
        print("usage: agent.py export-migration <destination-folder> [--skip cloud,notes,retro,reading_plans]")
        return 1
    skip: set[str] = set()
    rest = list(args)
    if "--skip" in rest:
        i = rest.index("--skip")
        if i + 1 < len(rest):
            skip = {s.strip() for s in rest[i + 1].split(",") if s.strip()}
        rest = rest[:i] + rest[i + 2:]
    dest = Path(rest[0])
    dest.mkdir(parents=True, exist_ok=True)
    pw = _hidden("Password to protect the fleet-identity part: ")
    if not pw:
        print("A password is required - the identity file holds device keys and security state in the clear otherwise.")
        return 1
    if pw != _hidden("Repeat: "):
        print("They didn't match.")
        return 1
    included = fleet_export.export_bundle(_FLEET_PATHS, dest / "fleet.hlfe", pw)
    print(f"Fleet identity: {len(included)} file(s).")
    roots = migrate_pack.data_roots(server_app)
    for name in sorted(roots):
        if name in skip:
            print(f"Skipping {name} (--skip).")
    manifest = migrate_pack.export_data(roots, dest, skip, log=lambda rel: print(f"  {rel}"))
    for name, info in manifest["categories"].items():
        print(f"{name}: {info['copied']} copied, {info['already_there']} already there ({info['source']})")
    print(f"\nWritten to {dest}. Keep the password - you'll need it on the new server.")
    print("Remember the movies/music/books library folders separately: move or remount that drive on")
    print("the new machine and point config.toml's [library] at it there - this tool doesn't touch it.")
    return 0


def import_migration_cmd(args: list[str]) -> int:
    """`agent.py import-migration <folder>`: run on the NEW server, after a normal `install.sh` (so
    this server already has its own config.toml and chosen data paths) - imports the fleet identity
    (overwriting this server's own, same confirmation as import-fleet) then copies the old server's
    local data into wherever THIS server is configured to keep it."""
    if not args:
        print("usage: agent.py import-migration <source-folder>")
        return 1
    src = Path(args[0])
    bundle = src / "fleet.hlfe"
    if not bundle.is_file():
        print(f"{bundle} not found - point this at the folder export-migration wrote.")
        return 1
    pw = _hidden("Password for the fleet-identity part: ")
    try:
        files = fleet_export.import_bundle(bundle, pw)
    except ValueError as e:
        print(str(e))
        return 1
    print(f"This export has {len(files)} identity file(s): {', '.join(sorted(files))}")
    print("Importing OVERWRITES this server's current config, device keys, security state, profiles")
    print("and tokens with the old server's. Its own local data (cloud/notes/mesh/retro/reading plans)")
    print("is copied in alongside what this server already has - new/changed files only, nothing of")
    print("this server's own is deleted.")
    try:
        ok = input("Type YES to continue: ").strip() == "YES"
    except (KeyboardInterrupt, EOFError):
        print()
        ok = False
    if not ok:
        print("Cancelled - nothing was changed.")
        return 1
    written = _write_identity(files)
    print(f"Identity restored: {len(written)} file(s).")
    result = migrate_pack.import_data(migrate_pack.data_roots(server_app), src, log=lambda rel: print(f"  {rel}"))
    for name, info in result["categories"].items():
        print(f"{name}: {info['copied']} copied, {info['already_there']} already there (into {info['dest']})")
    if result["unknown_on_this_server"]:
        print(f"Found but not copied (this agent version has no matching category): {', '.join(result['unknown_on_this_server'])}")
    print("\nRestart the agent now (agent.py restart) so it picks up the restored identity.")
    return 0


# ---------------------------------------------------------------------------- direct server-to-server sync
# (owner request, 2026-11-11: sync the new Linux server to this PC's server over p2p Wi-Fi) - peer_sync.py

def _my_addresses() -> list[str]:
    """This computer's own IPv4 addresses on its local networks (what the other server should dial)."""
    import socket

    found: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    try:  # the address the default route uses - no packet is actually sent
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("192.0.2.1", 9))
            found.insert(0, sk.getsockname()[0])
    except OSError:
        pass
    return [a for a in dict.fromkeys(found) if not a.startswith(("127.", "169.254."))]


def peer_offer_cmd(args: list[str]) -> int:
    """`agent.py peer-offer [--hours N] [--save file] | --close | --status`: run on the server that
    HAS the data. Opens a time-limited window in which another Homelab server on the same local
    network may copy this one (identity + data), and prints the command to run over there."""
    offer = server_app.PEER_OFFER_PATH
    if "--close" in args:
        print("Sync offer closed." if peer_sync.close_offer(offer) else "No sync offer was open.")
        return 0
    until = peer_sync.offer_until(offer)
    if "--status" in args:
        print(f"A sync offer is open until {time.strftime('%H:%M on %d %b', time.localtime(until))}." if until else "No sync offer is open.")
        return 0
    hours = 4.0
    if "--hours" in args and args.index("--hours") + 1 < len(args):
        try:
            hours = float(args[args.index("--hours") + 1])
        except ValueError:
            print("--hours needs a number")
            return 1
    token = server_app._key_file(server_app.PEER_TOKEN_PATH)
    try:
        pin = peer_sync.open_offer(offer, hours, server_app.protect_secret)
    except OSError as e:
        print(f"Could not open the offer ({e}). On Windows run this from an Administrator window; on Linux with sudo.")
        return 1
    code = peer_sync.make_code(token, pin)
    until = peer_sync.offer_until(offer)
    addresses = _my_addresses() or ["<this computer's address>"]
    command = f"agent.py peer-sync {addresses[0]}:{PORT} {code}"
    print(f"Sync offer open until {time.strftime('%H:%M on %d %b', time.localtime(until))}.")
    print("On the NEW server (already installed, on the same Wi-Fi or hotspot as this one), run:\n")
    print(f"    {command}\n")
    if len(addresses) > 1:
        print("This computer has more than one address; if that one does not answer, try: " + ", ".join(f"{a}:{PORT}" for a in addresses[1:]))
    print("No router between them? Turn on this PC's Mobile hotspot (or the Linux machine's) and join")
    print("the other one to it - then use the hotspot address (a Windows hotspot is 192.168.137.1).")
    print("The code only works on the local network and stops working when the offer ends")
    print("(`agent.py peer-offer --close` ends it now). Anyone holding it can copy this server until then.")
    if "--save" in args and args.index("--save") + 1 < len(args):
        out = Path(args[args.index("--save") + 1])
        try:
            out.write_text(command + "\n", encoding="utf-8")
            print(f"Command also written to {out} - delete that file afterwards.")
        except OSError as e:
            print(f"Could not write {out}: {e}")
    return 0


def spare_offer_cmd(args: list[str]) -> int:
    """`agent.py spare-offer [--close]`: on the main server. One spare at a time: a new offer ends the old one."""
    import spare_server
    if "--close" in args:
        print(spare_server.close()["message"])
        return 0
    if spare_server.OFFER.exists() and "--new" not in args:
        print("A spare is already set up. --close ends it, --new makes a new code (the old spare then stops copying).")
        return 1
    token = server_app._key_file(server_app.PEER_TOKEN_PATH)
    try:
        pin = spare_server.offer(server_app.protect_secret)
    except OSError as e:
        print(f"Could not do it ({e}). On Linux run this with sudo.")
        return 1
    print("Install Homelab on the second computer first. Then run this there:\n")
    print(f"    agent.py spare {(_my_addresses() or ['<this computer>'])[0]}:{PORT} {peer_sync.make_code(token, pin)}\n")
    print("Keep that line private: whoever has it can copy this server while on your network.")
    return 0


def spare_cmd(args: list[str]) -> int:
    import spare_server
    rest, lib_s = _opt(list(args), "--library")
    kinds = [k.strip() for k in (lib_s or "").split(",") if k.strip()]
    if len(rest) < 2 or [k for k in kinds if k not in peer_sync.LIBRARY_KINDS]:
        print("usage: agent.py spare <address> <code> [--library books,music,movies]   (run `agent.py spare-offer` on the main server to get them)")
        return 1
    try:
        info = spare_server.remember(rest[0], rest[1], CONFIG_PATH.parent / "spare-copy", kinds)
    except (peer_sync.PeerError, ValueError, OSError) as e:
        print(f"Could not start: {e}")
        return 1
    print(f"This computer is now the spare of {info.get('name', 'that server')}. First copy:")
    return spare_run_cmd([])


def spare_run_cmd(args: list[str]) -> int:
    import jsonfile
    import spare_server
    try:
        me = spare_server.visit(tuple((jsonfile.load(spare_server.MINE, {}) or {}).get("library") or ()))
    except ValueError as e:
        print(e)
        return 1
    return 1 if me.get("missed") else 0


def spare_take_cmd(args: list[str]) -> int:
    import spare_server
    roots: dict[str, Path] = {name: Path(r) for name, r in migrate_pack.data_roots(server_app).items()}
    roots["state"] = CONFIG_PATH.parent
    for kind in peer_sync.LIBRARY_KINDS:
        if dirs := server_app.library.dirs.get(kind):
            roots["library-" + kind] = Path(dirs[0])
    try:
        print(spare_server.take(_take_identity, roots, spare_server.answers, "--force" in args)["message"])
    except (ValueError, OSError) as e:
        print(f"Not done: {e}")
        return 1
    print("Restart it now: agent.py restart   (what was here before is kept as *.before-sync-* and *.before-spare)")
    return 0


def spare_back_cmd(args: list[str]) -> int:
    import spare_server
    try:
        print(spare_server.back()["message"])
    except ValueError as e:
        print(e)
        return 1
    return 0


def _opt(args: list[str], name: str) -> tuple[list[str], str | None]:
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            return args[:i] + args[i + 2:], args[i + 1]
        return args[:i], None
    return args, None


def _keep_old(path: Path, stamp: str) -> None:
    """A copy beside it before it is replaced - as private as the file itself, it holds the same keys."""
    try:
        shutil.copy2(path, path.with_name(f"{path.name}.before-sync-{stamp}"))
    except OSError as e:
        print(f"  could not keep the old {path.name}: {e}")


def _take_identity(files: dict[str, bytes]) -> tuple[list[str], str]:
    """Writes another server's identity files over this one's. config.toml is first made fit for
    this machine (`peer_sync.merge_config`); each replaced file is kept as *.before-sync-<time>."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    written = []
    for name, data in files.items():
        target = _FLEET_PATHS.get(name)
        if target is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if name == "config.toml":
            mine = target.read_text(encoding="utf-8") if target.is_file() else ""
            text, notes = peer_sync.merge_config(data.decode("utf-8", "replace"), mine, sys.platform == "win32")
            data = text.encode("utf-8")
            for n in notes:
                print(f"  config: {n}")
        if target.is_file():  # this server's own copy stays beside it, in case this was a mistake
            _keep_old(target, stamp)
        target.write_bytes(data)
        if name != "config.toml":
            server_app.protect_secret(target)
        written.append(name)
    return written, stamp


def peer_sync_cmd(args: list[str]) -> int:
    """`agent.py peer-sync <address> <code> [--identity|--no-identity] [--skip a,b] [--library books,music,movies] [--yes]`:
    run on the NEW server. Pulls from the server at <address> what this one is missing. Safe to run
    again: only new or changed files travel, a file cut off half way carries on, nothing is deleted."""
    rest, skip_s = _opt(list(args), "--skip")
    rest, lib_s = _opt(rest, "--library")
    flags = {a for a in rest if a.startswith("--")}
    rest = [a for a in rest if not a.startswith("--")]
    if len(rest) < 2:
        print("usage: agent.py peer-sync <address> <code> [--identity|--no-identity] [--skip cloud,notes,retro,reading_plans]")
        print("                          [--library books,music,movies] [--yes]")
        print("Get <address> and <code> by running `agent.py peer-offer` on the server that has the data.")
        return 1
    skip = {s.strip() for s in (skip_s or "").split(",") if s.strip()}
    kinds = [k.strip() for k in (lib_s or "").split(",") if k.strip()]
    bad = [k for k in kinds if k not in peer_sync.LIBRARY_KINDS]
    if bad:
        print(f"--library takes any of: {', '.join(peer_sync.LIBRARY_KINDS)} (not {', '.join(bad)})")
        return 1
    try:
        peer = peer_sync.Peer(rest[0], rest[1])
        info = peer.info()
    except (peer_sync.PeerError, ValueError) as e:
        print(f"Could not start: {e}")
        return 1
    print(f"Connected to {info.get('name', '?')} (agent {info.get('version', '?')}).")
    cats = info.get("categories") or {}
    for name, c in sorted(cats.items()):
        if c.get("files"):
            print(f"  {name}: {c['files']} file(s), {c['bytes'] / 1e6:,.0f} MB")

    # -- identity: makes every already-paired phone / watch / pen treat this server as that one
    want_identity = "--identity" in flags
    if not want_identity and "--no-identity" not in flags and "--yes" not in flags and sys.stdin and sys.stdin.isatty():
        print("\nAlso take over that server's IDENTITY? Every device paired with it then accepts this server")
        print("as the same one (for moving house to this machine). It OVERWRITES this server's own device")
        print("keys, accounts, security state and tokens. Say no to only copy the data.")
        try:
            want_identity = input("Type YES to take the identity, anything else for data only: ").strip() == "YES"
        except (KeyboardInterrupt, EOFError):
            print()
            return 1
    if want_identity:
        import tempfile

        try:
            blob = peer.identity()
            with tempfile.TemporaryDirectory() as t:
                f = Path(t) / "fleet.hlfe"
                f.write_bytes(blob)
                files = fleet_export.import_bundle(f, peer.pin)
        except (peer_sync.PeerError, ValueError) as e:
            print(f"Identity not copied: {e}")
            return 1
        written, stamp = _take_identity(files)
        print(f"Identity taken over: {len(written)} file(s) (this server's previous ones kept as *.before-sync-{stamp}).")

    # -- data: into wherever THIS server keeps each kind (its paths were read before anything changed)
    roots: dict[str, Path] = {name: Path(r) for name, r in migrate_pack.data_roots(server_app).items() if name not in skip}
    for kind in kinds:
        dirs = server_app.library.dirs.get(kind) or []
        if not dirs:
            print(f"library {kind}: this server has no {kind} folder in config.toml's [library] - skipped")
            continue
        roots["library-" + kind] = Path(dirs[0])
    failed = 0
    for name, dest in roots.items():
        if not (cats.get(name) or {}).get("files"):
            continue
        print(f"\n{name} -> {dest}")
        try:
            r = peer_sync.pull_category(peer, name, dest, log=print)
        except peer_sync.PeerError as e:
            print(f"  stopped: {e}")
            failed += 1
            continue
        failed += r["failed"]
        print(f"{name}: {r['copied']} fetched ({r['bytes'] / 1e6:,.0f} MB), {r['already_there']} already here" + (f", {r['failed']} FAILED" if r["failed"] else ""))
    if not kinds:
        print("\nMovies/music/books were not copied (they can be huge). To bring some over Wi-Fi too, add")
        print("e.g. `--library books` - they land in this server's own first folder of that kind.")
    if want_identity:
        print("\nRestart the agent now (agent.py restart) so it picks up the identity.")
    if failed:
        print(f"\n{failed} file(s) did not come over - run the same command again; it carries on from where it stopped.")
        return 1
    print("\nDone. Run the same command again any time to bring over what changed since.")
    return 0


# ---------------------------------------------------------------------------- the whole server in a folder
# (owner request, 2026-11-11: everything pre-set in the installer pack, nothing typed on the new machine) - seed_pack.py

def export_seed_cmd(args: list[str]) -> int:
    """`agent.py export-seed <folder> [--skip cloud,retro,...]`: run on the server that HAS everything.
    Writes identity (config with tunnel token, Steam, passwords; device keys; accounts), every other
    state file, this server's own data, and KEY.txt - the key that opens it. No questions asked.
    Whoever holds that folder holds the server: keep the drive safe."""
    rest, skip_s = _opt(list(args), "--skip")
    if not rest:
        print("usage: agent.py export-seed <folder> [--skip cloud,notes,retro,reading_plans]")
        return 1
    dest = Path(rest[0])
    skip = {x.strip() for x in (skip_s or "").split(",") if x.strip()}
    try:
        info = seed_pack.write_seed(CONFIG_PATH.parent, _FLEET_PATHS, dest)
    except OSError as e:
        print(f"Could not write to {dest}: {e}")
        return 1
    print(f"Identity: {len(info['identity'])} file(s) - {', '.join(sorted(info['identity']))}")
    print(f"Other state: {len(info['extras'])} file(s)")
    manifest = migrate_pack.export_data(migrate_pack.data_roots(server_app), dest, skip)
    for name, c in manifest["categories"].items():
        print(f"{name}: {c['copied']} copied, {c['already_there']} already there ({c['source']})")
    print(f"\nWritten to {dest}, with its key in {dest / seed_pack.KEY_NAME}.")
    print("That folder alone can rebuild this server - treat the drive like the server's keys.")
    return 0


def import_seed_cmd(args: list[str]) -> int:
    """`agent.py import-seed <folder> [--key-file F]`: run on the NEW server, after install. Asks
    nothing. Takes over the identity (config made fit for this machine), the other state files and
    the data. What it replaces is kept beside it as *.before-sync-<time>."""
    rest, key_file = _opt(list(args), "--key-file")
    if not rest:
        print("usage: agent.py import-seed <folder> [--key-file <file>]")
        return 1
    seed = Path(rest[0])
    try:
        key = seed_pack.read_key(seed, Path(key_file) if key_file else None)
        files = fleet_export.import_bundle(seed / "fleet.hlfe", key)
    except (ValueError, OSError) as e:
        print(f"Could not open the seed: {e}")
        return 1
    roots = migrate_pack.data_roots(server_app)       # this server's own folders, read before config changes
    written, stamp = _take_identity(files)
    print(f"Identity: {len(written)} file(s) - {', '.join(sorted(written))}")
    try:
        extras = seed_pack.restore_extras(seed, CONFIG_PATH.parent, key, lambda p: _keep_old(p, stamp))
    except ValueError as e:
        print(f"Other state not restored: {e}")
        return 1
    for name in extras:
        if "/" not in name:
            server_app.protect_secret(CONFIG_PATH.parent / name)
    print(f"Other state: {len(extras)} file(s)")
    print("Copying the data (a big retro library takes a while; safe to run again if interrupted)...", flush=True)
    done = [0]

    def tick(_rel: object) -> None:
        done[0] += 1
        if done[0] % 250 == 0:
            print(f"  {done[0]} files copied...", flush=True)
    result = migrate_pack.import_data(roots, seed, log=tick)
    for name, c in result["categories"].items():
        print(f"{name}: {c['copied']} copied, {c['already_there']} already there (into {c['dest']})")
    print("Restart the agent now (agent.py restart) so it picks all of this up.")
    return 0
