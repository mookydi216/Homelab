"""Update a running Homelab server to a new release without uninstalling or answering questions.

Only program files change. Settings, accounts, keys, the cloud and every other piece of state stay:
the copy takes only the file types a release ships (see `is_program`), so `config.toml`, `*.json`,
`*-token.txt`, `cloud/`, `apps/` data and friends are never touched.

    update.bat / update.sh      in the NEW release's agent/ folder (they run the line below)
    python server_update.py --from <new release folder or its agent/> [--to <installed agent folder>]
    agent.py update --from <folder>          the same, from the installed agent

Steps: check it is a Homelab agent of the same or a newer version -> back up the current program
files to backup-<version>/ (the last 2 are kept) -> stop the agent -> copy the new files ->
pip install -r requirements.txt -> publish the bundled APKs and desktop app to apps/ -> start the
agent and wait until it answers with the new version. If it doesn't, the backup is put back and the
old version is started again.

From a manager phone the release zip is uploaded like an app update; the agent checks it (see
`check_zip`), unpacks it and runs these same steps (Windows: in a detached helper; Linux/systemd: in
the agent, which then exits so systemd starts the new version). `boot_guard` is the safety net there:
a new version that keeps crashing at start is rolled back after a few tries.

Standard library only: this file runs with whatever Python the installed agent uses, from the NEW
release, before that release's dependencies are installed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

import jsonfile

PROGRAM_EXT = {".py", ".html", ".bat", ".sh", ".ps1", ".command"}
PROGRAM_NAMES = {"requirements.txt", "config.example.toml"}
KEEP_BACKUPS = 2
BOOT_TRIES = 3          # a new version that dies at start this many times in a row is rolled back
MARKER = "update-pending.json"
STATUS = "update-status.json"
ZIP_MAX_BYTES = 1024 * 2**20
ZIP_MAX_FILES = 20_000

Say = Callable[[str], None]


class UpdateError(Exception):
    """The update can't go ahead (or failed and was rolled back); the message says why."""


# ---------------------------------------------------------------------------- what is a program file

def is_program(name: str) -> bool:
    """A file a release ships and an update may replace. Everything else in the folder is state."""
    return Path(name).suffix.lower() in PROGRAM_EXT or name in PROGRAM_NAMES or name.startswith("vendor_")  # vendor_*: bundled libraries


def program_files(folder: Path) -> list[Path]:
    """The program files directly in `folder` (the agent folder is flat; sub-folders are all state)."""
    return sorted(f for f in folder.iterdir() if f.is_file() and not f.is_symlink() and is_program(f.name))


def read_version(agent_dir: Path) -> str | None:
    """`__version__` from version.py, read as text (never imported: it may be an untrusted upload)."""
    try:
        m = re.search(r'__version__\s*=\s*["\']([0-9][0-9A-Za-z.\-+]*)["\']', (agent_dir / "version.py").read_text())
    except OSError:
        return None
    return m.group(1) if m else None


def vtuple(v: str | None) -> tuple[int, ...]:
    """'2.3.0' -> (2, 3, 0). Installs from before version.py existed count as 2.2.0."""
    return tuple(int(x) for x in re.findall(r"\d+", v or "2.2.0")[:4])


def installed_version(here: Path) -> str:
    return read_version(here) or "2.2.0"


def find_release(root: Path) -> Path:
    """The agent/ folder of a release: `root` itself, root/agent or root/<one folder>/agent."""
    for cand in (root, root / "agent", *[d / "agent" for d in sorted(root.glob("*")) if d.is_dir()]):
        if (cand / "agent.py").is_file() and (cand / "version.py").is_file():
            return cand
    raise UpdateError(f"{root} isn't a Homelab release (no agent/agent.py + version.py in it)")


# ---------------------------------------------------------------------------- a release zip

def check_zip(path: Path) -> str:
    """Make sure an uploaded release zip is complete and unchanged: every file in it must be listed
    with the right SHA-256 in its own SHA256SUMS, and nothing may be unlisted, outside its top
    folder, or a link. Returns the top folder name."""
    try:
        return _check_zip(path)
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, RuntimeError) as e:
        raise UpdateError(f"not a valid release zip ({e})") from None


def _check_zip(path: Path) -> str:
    z = zipfile.ZipFile(path)
    with z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if not infos or len(infos) > ZIP_MAX_FILES or sum(i.file_size for i in infos) > ZIP_MAX_BYTES:
            raise UpdateError("that zip is empty or too big to be a Homelab release")
        tops = {i.filename.split("/", 1)[0] for i in z.infolist()}
        if len(tops) != 1:
            raise UpdateError("a release zip has exactly one top folder (homelab-<version>/)")
        top = tops.pop()
        sums_name = f"{top}/SHA256SUMS"
        if sums_name not in z.namelist():
            raise UpdateError("this zip has no SHA256SUMS, so it can't be checked (use a release zip "
                              "made by tools/make_release.py, version 2.3 or newer)")
        listed: dict[str, str] = {}
        for line in z.read(sums_name).decode("utf-8", "replace").splitlines():
            if line.strip():
                digest, _, name = line.strip().partition("  ")
                listed[f"{top}/{name}"] = digest.lower()
        for i in infos:
            name = i.filename
            if name == sums_name:
                continue
            parts = name.split("/")
            if name.startswith(("/", "\\")) or ".." in parts or "\\" in name or ":" in name:
                raise UpdateError(f"unsafe path in the zip: {name}")
            if (i.external_attr >> 16) & 0o170000 == 0o120000:
                raise UpdateError(f"links aren't allowed in a release zip: {name}")
            want = listed.pop(name, None)
            if want is None:
                raise UpdateError(f"{name} isn't listed in SHA256SUMS")
            if hashlib.sha256(z.read(i)).hexdigest() != want:
                raise UpdateError(f"{name} doesn't match SHA256SUMS - the zip is damaged or was changed")
        if listed:
            raise UpdateError(f"files listed in SHA256SUMS are missing: {', '.join(sorted(listed)[:3])}")
    return top


def unpack(path: Path, dest: Path) -> Path:
    """Unpack a checked release zip into `dest` (emptied first); returns the release's agent/ folder."""
    top = check_zip(path)
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(path) as z:
        z.extractall(dest)
    return find_release(dest / top)


# ---------------------------------------------------------------------------- status for the phone

def write_status(here: Path, state: str, detail: str = "", **extra: Any) -> None:
    data = {"state": state, "detail": detail, "t": int(time.time()), **extra}
    try:
        _write_json(here / STATUS, data)
    except OSError:
        pass


def read_status(here: Path) -> dict[str, Any]:
    try:
        return json.loads((here / STATUS).read_text())
    except (OSError, ValueError):
        return {}


# --------------------------------------------------------------------------- status helpers
STATE_WORDS = {"installing": "installing", "restarting": "restarting", "done": "up to date",
               "failed": "failed", "rolled back": "rolled back"}


def state_word(state: str) -> str:
    """A friendly word for the last update state."""
    return STATE_WORDS.get(str(state), str(state or "unknown"))


def version_text(v: str | None) -> str:
    """A version string for a chip, or 'unknown'."""
    return str(v) if v else "unknown"


def update_word(current: str | None, latest: str | None) -> str:
    """A plain line for whether an update is available, by comparing version numbers."""
    if not latest:
        return "no release found"
    if vtuple(latest) > vtuple(current):
        return f"update available: {version_text(current)} → {version_text(latest)}"
    return "up to date"


def status_line(status: dict[str, Any]) -> str:
    """One line for the update status: state, versions and detail."""
    s = status or {}
    line = state_word(s.get("state"))
    frm, to = version_text(s.get("frm")), version_text(s.get("to"))
    if s.get("frm") and s.get("to"):
        line += f" ({frm} → {to})"
    detail = str(s.get("detail") or "")
    return line + (f" - {detail[:60]}" if detail else "")


def program_summary(names: list[str]) -> dict[str, Any]:
    """A card for a release's program files: total and how many are vendor libraries."""
    rows = names or []
    vendor = sum(1 for n in rows if str(n).startswith("vendor_"))
    return {"total": len(rows), "vendor": vendor, "own": len(rows) - vendor,
            "text": f"{len(rows)} program file{'s' if len(rows) != 1 else ''} ({vendor} bundled)"}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    jsonfile.save(path, data, indent=1, private=False)


# ---------------------------------------------------------------------------- backup / copy / restore

def backup(here: Path, version: str) -> Path:
    """Copy the current program files to backup-<version>/ and keep only the newest KEEP_BACKUPS."""
    dst = here / f"backup-{version}"
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir()
    for f in program_files(here):
        shutil.copy2(f, dst / f.name)
    olds = sorted((d for d in here.glob("backup-*") if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
    for d in olds[KEEP_BACKUPS:]:
        if d != dst:
            shutil.rmtree(d, ignore_errors=True)
    return dst


def _copy_in(src: Path, dst: Path) -> None:
    """Replace one file safely: write next to it, then swap (never a half-written agent.py)."""
    tmp = dst.with_name(dst.name + ".new")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def _drop_bytecode(here: Path) -> None:
    """Python trusts a cached .pyc whose source has the same size and modification second; release files
    can match the old ones on both (version.py "2.3.0" -> "2.3.1"), so the cache goes with every swap."""
    shutil.rmtree(here / "__pycache__", ignore_errors=True)


def copy_program(src_agent: Path, here: Path) -> list[str]:
    """Copy the new release's program files over the installed ones. Returns the names that are new."""
    added = []
    for f in program_files(src_agent):
        if not (here / f.name).exists():
            added.append(f.name)
        _copy_in(f, here / f.name)
    _drop_bytecode(here)
    return added


def restore(here: Path, say: Say = print) -> bool:
    """Put back the program files from the pending update's backup. Returns False if nothing to do."""
    try:
        info = json.loads((here / MARKER).read_text())
    except (OSError, ValueError):
        return False
    bk = here / info.get("backup", "")
    if not info.get("backup") or not bk.is_dir():
        (here / MARKER).unlink(missing_ok=True)
        return False
    for f in program_files(bk):
        _copy_in(f, here / f.name)
    for name in info.get("added", []):
        if is_program(name) and "/" not in name and "\\" not in name:
            (here / name).unlink(missing_ok=True)
    _drop_bytecode(here)
    (here / MARKER).unlink(missing_ok=True)
    say(f"Rolled back to {info.get('from', 'the previous version')}.")
    write_status(here, "rolled back", f"{info.get('to')} didn't start; {info.get('from')} is running again",
                 frm=info.get("from"), to=info.get("to"))
    return True


def pip_install(here: Path, python: str = sys.executable) -> None:
    r = subprocess.run([python, "-m", "pip", "install", "-q", "-r", str(here / "requirements.txt")],
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise UpdateError("installing the Python libraries failed:\n" + (r.stderr or r.stdout)[-800:])


def _retro_root(here: Path) -> Path:
    """The same folder server_app uses for the handhelds."""
    if os.environ.get("HOMELAB_RETRO"):
        return Path(os.environ["HOMELAB_RETRO"])
    try:
        import tomllib
        return Path(tomllib.loads((here / "config.toml").read_text(encoding="utf-8")).get("retro_root") or here / "retro")
    except (OSError, ValueError, ImportError):
        return here / "retro"


def _publish_retro(src: Path, dst: Path, say: Say) -> None:
    """The handhelds' apps: they fetch what changed on their next sync. The replaced files stay in one zip beside the folder."""
    changed = [f for f in sorted(src.rglob("*")) if f.is_file() and not f.is_symlink()
               and not ((dst / f.relative_to(src)).is_file() and (dst / f.relative_to(src)).read_bytes() == f.read_bytes())]
    if not changed:
        return
    dst.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst.parent / "pushed-before-update.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in changed:
            if (old := dst / f.relative_to(src)).is_file():
                z.write(old, f.relative_to(src).as_posix())
    for f in changed:
        to = dst / f.relative_to(src)
        to.parent.mkdir(parents=True, exist_ok=True)
        _copy_in(f, to)
    say(f"  updated the handhelds' apps ({len(changed)} files)")


def publish_bundled(src_agent: Path, here: Path, say: Say = print) -> int:
    """Put the release's phone / watch / Watch Finder APKs and desktop app where devices fetch updates.
    An APK is skipped if the server already offers a newer one, or if it is signed with a different key
    than the one on offer (devices couldn't install it over the app they have)."""
    root, n = src_agent.parent, 0
    apps = here / "apps"
    if (root / "apks").is_dir():
        apps.mkdir(exist_ok=True)
        try:
            import apps as apks
        except ImportError:
            apks = None
        for apk in sorted((root / "apks").glob("*.apk")):
            dst = apps / apk.name
            if apks is not None and dst.exists():
                try:
                    old, new = apks.manifest_info(dst), apks.manifest_info(apk)
                    if new["version_code"] < old["version_code"]:
                        say(f"  kept {dst.name} {old['version_name']} (newer than the release's {new['version_name']})")
                        continue
                    if apks.signer_digest(dst) and apks.signer_digest(apk) != apks.signer_digest(dst):
                        say(f"  ! skipped {apk.name}: signed with a different key than the one your devices have")
                        continue
                except (OSError, ValueError):
                    pass
            _copy_in(apk, dst)
            n += 1
    if (root / "desktop").is_dir():
        dst = apps / "desktop"
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(root / "desktop", dst, ignore=shutil.ignore_patterns(".venv", "__pycache__"))
    if (root / "retro" / "pushed").is_dir():
        _publish_retro(root / "retro" / "pushed", _retro_root(here) / "pushed", say)
    cc = src_agent / "webui_cyberchef"  # vendored static bundle (see webui_server.py's _cc): its own folder
    if cc.is_dir():                    # layout matters to it, so it travels whole rather than through program_files
        dst = here / "webui_cyberchef"
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(cc, dst)
    return n


# ---------------------------------------------------------------------------- the update itself

def install(src_agent: Path, here: Path, say: Say = print, pip: bool = True) -> dict[str, Any]:
    """Everything except the restart: check, back up, copy, libraries, apps. Leaves the update-pending
    marker that `boot_guard` / `confirm` use. On any error the old files are put back."""
    src_agent, here = src_agent.resolve(), here.resolve()
    if src_agent == here:
        raise UpdateError("that is the installed folder itself - point --from at the NEW release")
    new, cur = read_version(src_agent), installed_version(here)
    if not new or not (src_agent / "agent.py").is_file():
        raise UpdateError(f"{src_agent} isn't a Homelab agent folder")
    if vtuple(new) < vtuple(cur):
        raise UpdateError(f"the release is {new}, older than the installed {cur} - not downgrading")
    say(f"Updating the Homelab server {cur} -> {new}")
    write_status(here, "installing", f"{cur} -> {new}", frm=cur, to=new)
    bk = backup(here, cur)
    say(f"  backed up the program files to {bk.name}/")
    info = {"backup": bk.name, "from": cur, "to": new, "tries": 0, "t": int(time.time()), "added": []}
    _write_json(here / MARKER, info)
    try:
        info["added"] = copy_program(src_agent, here)
        _write_json(here / MARKER, info)
        say("  copied the new program files (settings, accounts, keys and data are untouched)")
        if pip:
            say("  installing the Python libraries...")
            pip_install(here)
        n = publish_bundled(src_agent, here, say)
        if n:
            say(f"  published {n} app(s) for your devices")
    except Exception as e:
        restore(here, say)
        write_status(here, "failed", str(e), frm=cur, to=new)
        raise UpdateError(f"update stopped, nothing changed: {e}") from None
    return info


def boot_guard(here: Path) -> None:
    """Called first thing when the agent starts. A pending update that has already failed to start
    BOOT_TRIES times is rolled back, and this process exits so the old version starts instead."""
    p = here / MARKER
    if not p.exists():
        return
    try:
        info = json.loads(p.read_text())
        info["tries"] = int(info.get("tries", 0)) + 1
        _write_json(p, info)
    except (OSError, ValueError):
        return
    if info["tries"] > BOOT_TRIES:
        print(f"The updated agent ({info.get('to')}) failed to start {BOOT_TRIES} times - rolling back.", flush=True)
        if restore(here):
            os._exit(75)  # the service starts the restored (old) version


def started(here: Path) -> None:
    """The new version got as far as serving (review A3, 2026-11-24): quick restarts after this - an owner testing,
    a dependency restarting it - are not failed starts, so the try counter starts again from zero. A version that
    crashes before it serves never calls this and is still rolled back after BOOT_TRIES attempts."""
    p = here / MARKER
    try:
        info = json.loads(p.read_text())
        if int(info.get("tries", 0)):
            info["tries"] = 0
            _write_json(p, info)
    except (OSError, ValueError):
        pass


def confirm(here: Path, version: str) -> bool:
    """The new version is up and serving: the update is final. Returns True if one was pending."""
    p = here / MARKER
    if not p.exists():
        return False
    try:
        info = json.loads(p.read_text())
    except (OSError, ValueError):
        info = {}
    if info.get("to") and info["to"] != version:
        return False
    p.unlink(missing_ok=True)
    shutil.rmtree(here / "update-tmp", ignore_errors=True)  # an unpacked upload from the phone
    write_status(here, "done", f"updated to {version}", frm=info.get("from"), to=version)
    return True


def _config_port(here: Path) -> int:
    try:
        m = re.search(r"(?m)^\s*port\s*=\s*(\d+)", (here / "config.toml").read_text())
        return int(m.group(1)) if m else 8791
    except (OSError, PermissionError):
        return 8791


def running_version(port: int) -> str | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/lan/hello", timeout=2) as r:
            return json.loads(r.read()).get("version")
    except Exception:  # noqa: BLE001 - not up (yet)
        return None


def _service(here: Path) -> Any:  # noqa: ANN401
    """The installed service.py (after the copy, that is the new release's)."""
    sys.path.insert(0, str(here))
    import importlib

    import service

    return importlib.reload(service)


def run(src_root: Path, here: Path, say: Say = print, pip: bool = True) -> bool:
    """The whole update from the PC (or a detached helper): install, restart, verify, roll back."""
    src_agent = find_release(src_root)
    port = _config_port(here)
    svc = _service(here)
    say("Stopping the agent...")
    svc.stop(here, port, say)
    try:
        info = install(src_agent, here, say, pip=pip)
    except UpdateError as e:
        say(str(e))
        svc.start(here, port, say)
        return False
    svc = _service(here)
    write_status(here, "restarting", f"starting {info['to']}", frm=info["from"], to=info["to"])
    say("Starting the new version...")
    if svc.start(here, port, say) and svc.wait_until(lambda: running_version(port) == info["to"], 30):
        confirm(here, info["to"])
        say(f"OK: the Homelab server now runs {info['to']}.")
        return True
    say(f"The new version didn't answer - putting {info['from']} back.")
    svc.stop(here, port, say)
    restore(here, say)
    _service(here).start(here, port, say)
    return False


def default_target() -> Path | None:
    """Where the agent is installed: C:\\ProgramData\\HomelabAgent on Windows; on Linux the folder the
    homelab-agent service runs in."""
    if os.name == "nt":
        p = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "HomelabAgent"
        return p if (p / "agent.py").exists() else None
    unit = Path("/etc/systemd/system/homelab-agent.service")
    try:
        m = re.search(r"(?m)^WorkingDirectory=(.+)$", unit.read_text())
        return Path(m.group(1).strip()) if m else None
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Update the installed Homelab server to a new release.")
    ap.add_argument("--from", dest="src", required=True, help="the new release folder (or its agent/ folder)")
    ap.add_argument("--to", dest="dst", help="the installed agent folder (found automatically)")
    ap.add_argument("--no-pip", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    dst = Path(a.dst) if a.dst else default_target()
    if dst is None or not (dst / "agent.py").exists():
        print("Couldn't find the installed agent. Pass --to <folder> (where agent.py and config.toml are).")
        return 2
    try:
        return 0 if run(Path(a.src), dst, pip=not a.no_pip) else 1
    except UpdateError as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
