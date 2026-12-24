"""The `agent.py` commands and the homelab.bat / homelab.sh menus (I7). Uses temp config/state, never the
live files. Run with the agent's venv python:  python test_cli.py"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "CliTest"\ntoken = "clitoken0123456789abcdef"\nport = 18795\ntunnel = "none"\n')
ENV = {**os.environ, "HOMELAB_AGENT_CONFIG": str(TMP / "config.toml"), "HOMELAB_ACCESS": str(TMP / "access.json"),
       "HOMELAB_SECURITY": str(TMP / "security.json"), "HOMELAB_PROFILES": str(TMP / "profiles.json"),
       "HOMELAB_CLOUD": str(TMP / "cloud"), "HOMELAB_SSH_KEYS": str(TMP / "ssh_keys.json"),
       "HOMELAB_STORAGE": str(TMP / "storage.json"), "HOMELAB_APPS": str(TMP / "apps")}
os.environ.update(ENV)
sys.path.insert(0, str(HERE))

import cli  # noqa: E402
from version import __version__ as AGENT_VERSION  # noqa: E402


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


def agent(*args: str, stdin: str = "") -> tuple[int, str]:
    r = subprocess.run([sys.executable, str(HERE / "agent.py"), *args], input=stdin, capture_output=True,
                       text=True, env=ENV, cwd=HERE, timeout=120)
    return r.returncode, r.stdout + r.stderr


# ---- the command table and help
code, out = agent("help")
check(code == 0, "help: runs")
for c in cli.COMMANDS:
    check(re.search(rf"^\s+{re.escape(c.name)}\b", out, re.M) is not None, f"help lists '{c.name}'")
names = [w for c in cli.COMMANDS for w in (c.name, *c.aliases)]
check(len(names) == len(set(names)), "no two commands share a name or alias")
for old, new in (("master", "master-code"), ("webpassword", "web-password"), ("password", "pen-password"),
                 ("publish", "publish-app"), ("thaw", "unfreeze-drive"), ("profile", "accounts"), ("account", "accounts")):
    check(cli.find(old) is cli.find(new) and cli.find(new) is not None, f"old name '{old}' still works ('{new}')")
code, out = agent("no-such-command")
check(code == 2 and "Unknown command" in out and "Everyday" in out, "unknown command: exit 2 and the list")


# ---- every menu item runs a real command, and both menus offer the same items
def menu_items(text: str) -> list[str]:
    return re.findall(r"^\s*(\d+\)\s.+?)\s*$", text, re.M)


sh = (HERE / "homelab.sh").read_text()
bat = (HERE / "homelab.bat").read_text().replace("\r\n", "\n")
sh_menu = sh.split("MENU")[1]  # the heredoc the menu prints
check(menu_items(sh_menu) == menu_items(re.sub(r"(?m)^echo ", "", bat)), "homelab.sh and homelab.bat show the same numbered items")
sh_cmds = re.findall(r"\brun ([a-z][\w-]*)", sh.split('case "$c" in')[1])
bat_cmds = re.findall(r"call :(?:user|admin) ([a-z][\w-]*)", bat)
for word in sorted(set(sh_cmds + bat_cmds)):
    check(cli.find(word) is not None, f"menu item command '{word}' exists")
check(set(sh_cmds) == set(bat_cmds), "both menus run the same commands")
sh_case = sh.split('case "$c" in')[1]
for item in menu_items(sh_menu):
    n = item.split(")")[0]
    check(re.search(rf"^\s+{n}\) ", sh_case, re.M) is not None, f"homelab.sh handles item {n}")
    check(f'if "%c%"=="{n}"' in bat, f"homelab.bat handles item {n}")


# ---- light commands (no server running)
code, out = agent("status")
check(code == 1 and "NOT answering" in out and AGENT_VERSION in out, "status: says the agent isn't answering")
if os.name != "nt":  # on Windows `pair` first tries to start the scheduled task and waits for it
    code, out = agent("pair")
    check(code == 0 and "isn't answering" in out, "pair: says the agent isn't answering (no state files needed)")
code, out = agent("update")
check(code == 2 and "usage" in out, "update without a folder: usage")
code, out = agent("update", "--from", str(TMP / "nothing-here"))
check(code == 1, "update from a folder that isn't a release: refused")
(TMP / "agent.log").write_text("".join(f"line {i}\n" for i in range(500)))
code, out = agent("log", "5")
check(code == 0 and out.split() == ["line", "495", "line", "496", "line", "497", "line", "498", "line", "499"],
      "log: shows the newest lines of agent.log")

# ---- commands that change the state files
code, out = agent("master-code")
check(code == 0 and "NOT set" in out, "master-code: not set yet")
code, out = agent("master", "reset")
check(code == 0 and re.search(r"\d{12}", out) is not None, "master reset (old name): a new 12-digit code")
code, out = agent("lockdown", "on")
check(code == 0 and "ON" in out, "lockdown on")
code, out = agent("lockdown", "off")
check(code == 0 and "lifted" in out, "lockdown off")
code, out = agent("accounts", "add", "anna", "cloud", stdin="annapassword1\nannapassword1\n")
code, out = agent("accounts", "list")
check(code == 0 and "anna" in out, "accounts: add and list")
code, out = agent("tunnel", "quick")
check(code == 0 and 'tunnel = "quick"' in (TMP / "config.toml").read_text(), "tunnel quick: saved in config.toml")
code, out = agent("tunnel", "ftp://nope")
check(code == 2, "tunnel: a bad address is refused")
code, out = agent("tunnel", stdin="1\n")
check(code == 0 and 'tunnel = "none"' in (TMP / "config.toml").read_text(), "tunnel: the menu choice 1 = Wi-Fi only")
code, out = agent("tunnel-service")
check(code == 0 and "nothing to do" in out, "tunnel-service: does nothing unless the tunnel is quick")
code, out = agent("ssh")
check(code == 0 and "OpenSSH Server" in out, "ssh: shows the server and keys")
code, out = agent("mirror", "plan")
check(code == 0 and "mirror" in out, "mirror plan")
code, out = agent("publish-app")
check(code == 2, "publish-app without an APK: usage")
code, out = agent("enroll")
check(code == 2, "enroll without a device: usage")
import security as security_mod  # noqa: E402

code, out = agent("unblock", "--list")
check(code == 0 and "No device is blocked" in out, "unblock --list: nothing blocked")
_sec = security_mod.Security(TMP / "security.json")
for _ in range(security_mod.SIGNIN_TRIES):
    _sec.record_failure("phone-1234567890ab", "signin", "Lost phone")
code, out = agent("unblock", "--list")
check(code == 0 and "phone-123456" in out and "Lost phone" in out, "unblock --list: shows the blocked device")
code, out = agent("unblock", "nothing-like-it")
check(code == 1, "unblock: an unknown device -> exit 1")
code, out = agent("unblock", "phone-12")
check(code == 0 and not security_mod.Security(TMP / "security.json").is_blocked("phone-1234567890ab"),
      "unblock <first characters of the id>: unblocked")
code, out = agent("passwords", stdin="q\n")
check(code == 0 and "Web UI password" in out, "passwords: the menu opens and closes")

# ---- the Linux / macOS menu itself
if os.name != "nt" and shutil.which("bash"):
    r = subprocess.run(["bash", str(HERE / "homelab.sh")], input="2\n\n7\nn\n0\n", capture_output=True, text=True,
                       env={**ENV, "HOMELAB_PY": sys.executable}, timeout=120)
    check(r.returncode == 0 and "Homelab Server Menu" in r.stdout and "NOT answering" in r.stdout,
          "homelab.sh: item 2 shows the status, 7 asks first, 0 quits")
    r = subprocess.run(["bash", str(HERE / "homelab.sh"), "2"], capture_output=True, text=True,
                       env={**ENV, "HOMELAB_PY": sys.executable}, timeout=120)
    check(r.returncode == 0 and "NOT answering" in r.stdout and "Homelab Server Menu" not in r.stdout,
          "homelab.sh 2: runs that one item and exits")
    r = subprocess.run(["bash", str(HERE / "homelab.sh")], input="", capture_output=True, text=True,
                       env={**ENV, "HOMELAB_PY": "/nonexistent/python"}, timeout=30)
    check(r.returncode == 1 and "install.sh" in r.stdout, "homelab.sh: says to install first when there's no venv")

print("\nALL cli + menu tests passed")
