"""Tests for server_update.py (N1) — run: python test_server_update.py"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

import server_update as su


def _installed(version: str | None = "2.2.0") -> Path:
    """A fake installed agent folder: program files plus the state an update must never touch."""
    d = Path(tempfile.mkdtemp()) / "HomelabAgent"
    d.mkdir()
    (d / "agent.py").write_text("print('old agent')\n")
    (d / "service.py").write_text("OLD = True\n")
    if version:
        (d / "version.py").write_text(f'__version__ = "{version}"\n')
    (d / "requirements.txt").write_text("fastapi\n")
    (d / "config.toml").write_text('name = "PC"\ntoken = "secret"\nport = 8791\n')
    (d / "profiles.json").write_text('{"profiles": {"anna": {}}}')
    (d / "finder-token.txt").write_text("tok")
    (d / "cloud").mkdir()
    (d / "cloud" / "photo.jpg").write_bytes(b"jpeg")
    (d / "apps").mkdir()
    return d


def _release(version: str = "2.3.0", extra: dict[str, str] | None = None) -> Path:
    """A fake unpacked release: homelab-<v>/agent/... plus a config.toml that must NOT be copied."""
    root = Path(tempfile.mkdtemp()) / f"homelab-{version}"
    a = root / "agent"
    a.mkdir(parents=True)
    (a / "agent.py").write_text("print('new agent')\n")
    (a / "version.py").write_text(f'__version__ = "{version}"\n')
    (a / "new_module.py").write_text("X = 1\n")
    (a / "service.py").write_text("NEW = True\n")
    (a / "requirements.txt").write_text("fastapi\n")
    (a / "config.toml").write_text('token = "attacker"\n')       # state in a release is ignored
    (a / "profiles.json").write_text("{}")
    for name, text in (extra or {}).items():
        (a / name).write_text(text)
    (root / "desktop").mkdir()
    (root / "desktop" / "homelab_desktop.py").write_text("# desktop\n")
    return root


def _zip(root: Path, tamper: str = "") -> Path:
    """Zip a release with its own SHA256SUMS, the way tools/make_release.py does."""
    out = root.parent / f"{root.name}.zip"
    sums = []
    with zipfile.ZipFile(out, "w") as z:
        for f in sorted(root.rglob("*")):
            if f.is_file():
                rel = f.relative_to(root).as_posix()
                data = f.read_bytes()
                z.writestr(f"{root.name}/{rel}", data + (b"!" if rel == tamper else b""))
                sums.append(f"{hashlib.sha256(data).hexdigest()}  {rel}")
        z.writestr(f"{root.name}/SHA256SUMS", "\n".join(sums) + "\n")
    return out


def test_only_program_files_are_program():
    for name in ("agent.py", "webui_app.html", "restart.bat", "install.sh", "install-windows.ps1",
                 "Setup Homelab Server.command", "requirements.txt", "config.example.toml"):
        assert su.is_program(name), name
    for name in ("config.toml", "profiles.json", "security.json", "finder-token.txt", "tunnel-url.txt",
                 "agent.log", "web-password.json", "cloudflared.exe"):
        assert not su.is_program(name), name


def test_install_keeps_state_and_rolls_back():
    here, rel = _installed(), _release()
    info = su.install(rel / "agent", here, say=lambda _: None, pip=False)
    assert info["from"] == "2.2.0" and info["to"] == "2.3.0"
    assert (here / "agent.py").read_text() == "print('new agent')\n" and (here / "new_module.py").exists()
    assert 'token = "secret"' in (here / "config.toml").read_text()          # never the release's
    assert "anna" in (here / "profiles.json").read_text()
    assert (here / "finder-token.txt").read_text() == "tok" and (here / "cloud" / "photo.jpg").exists()
    assert (here / "backup-2.2.0" / "agent.py").read_text() == "print('old agent')\n"
    assert not (here / "backup-2.2.0" / "config.toml").exists()              # backups hold program files only
    assert (here / "apps" / "desktop" / "homelab_desktop.py").exists()
    assert (here / su.MARKER).exists()
    assert su.restore(here, say=lambda _: None)
    assert (here / "agent.py").read_text() == "print('old agent')\n"
    assert not (here / "new_module.py").exists() and su.installed_version(here) == "2.2.0"
    assert not (here / su.MARKER).exists() and su.read_status(here)["state"] == "rolled back"


def test_refuses_older_and_non_releases():
    here = _installed("2.4.0")
    for bad in (_release("2.3.0") / "agent", Path(tempfile.mkdtemp())):
        try:
            su.install(bad, here, say=lambda _: None, pip=False)
        except su.UpdateError:
            pass
        else:
            raise AssertionError("should refuse")
    assert (here / "agent.py").read_text() == "print('old agent')\n"
    try:
        su.install(here, here, say=lambda _: None, pip=False)
        raise AssertionError("installing a folder over itself must be refused")
    except su.UpdateError:
        pass


def test_a_failed_copy_puts_everything_back():
    here, rel = _installed(), _release()
    orig = su.publish_bundled
    su.publish_bundled = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
    try:
        su.install(rel / "agent", here, say=lambda _: None, pip=False)
        raise AssertionError("should fail")
    except su.UpdateError as e:
        assert "nothing changed" in str(e)
    finally:
        su.publish_bundled = orig
    assert (here / "agent.py").read_text() == "print('old agent')\n" and not (here / "new_module.py").exists()
    assert su.read_status(here)["state"] == "failed"


def test_keeps_two_backups():
    here = _installed()
    for v in ("2.3.0", "2.3.1", "2.3.2"):
        su.install(_release(v) / "agent", here, say=lambda _: None, pip=False)
        su.confirm(here, v)
    assert sorted(d.name for d in here.glob("backup-*")) == ["backup-2.3.0", "backup-2.3.1"]
    assert su.installed_version(here) == "2.3.2"


def test_boot_guard_rolls_back_a_crashing_version():
    here = _installed()
    su.install(_release() / "agent", here, say=lambda _: None, pip=False)
    exits = []
    real_exit = os._exit
    os._exit = lambda code: exits.append(code)
    try:
        for _ in range(su.BOOT_TRIES):
            su.boot_guard(here)                       # starts that died before confirming
        assert not exits and (here / "agent.py").read_text() == "print('new agent')\n"
        su.boot_guard(here)                           # one more: give up on the new version
    finally:
        os._exit = real_exit
    assert exits == [75] and (here / "agent.py").read_text() == "print('old agent')\n"


def test_confirm_makes_it_final():
    here = _installed()
    su.install(_release() / "agent", here, say=lambda _: None, pip=False)
    (here / "update-tmp").mkdir()
    assert not su.confirm(here, "9.9.9")             # another version answering: not ours to confirm
    assert su.confirm(here, "2.3.0")
    assert not (here / su.MARKER).exists() and not (here / "update-tmp").exists()
    su.boot_guard(here)                               # nothing pending: does nothing
    assert su.read_status(here)["state"] == "done"


def test_check_zip():
    rel = _release()
    assert su.check_zip(_zip(rel)) == rel.name
    src = su.unpack(_zip(rel), Path(tempfile.mkdtemp()) / "update-tmp")
    assert su.read_version(src) == "2.3.0"
    for bad in (_zip(rel, tamper="agent/agent.py"),):
        try:
            su.check_zip(bad)
            raise AssertionError("a changed file must be refused")
        except su.UpdateError:
            pass
    # a file that isn't in SHA256SUMS, a path that climbs out, and no SHA256SUMS at all
    for extra in ((f"{rel.name}/agent/evil.py", b"x"), ("../evil.py", b"x")):
        z = _zip(_release())
        with zipfile.ZipFile(z, "a") as zz:
            zz.writestr(*extra)
        try:
            su.check_zip(z)
            raise AssertionError(f"{extra[0]} must be refused")
        except su.UpdateError:
            pass
    nosums = Path(tempfile.mkdtemp()) / "x.zip"
    with zipfile.ZipFile(nosums, "w") as z:
        z.writestr("homelab-2.3.0/agent/agent.py", "x")
    try:
        su.check_zip(nosums)
        raise AssertionError("a zip without SHA256SUMS must be refused")
    except su.UpdateError as e:
        assert "SHA256SUMS" in str(e)


def _fake_service(answers_with: str | None) -> str:
    """A service.py for the fake install: stop/start do nothing; the 'running' version is fixed."""
    return ("import time\n"
            "def stop(here, port, say=print): return True\n"
            "def start(here, port, say=print): return True\n"
            "def wait_until(check, seconds):\n    return check()\n"
            f"ANSWERS = {answers_with!r}\n")


def test_run_updates_and_verifies():
    here = _installed()
    (here / "service.py").write_text(_fake_service(None))
    rel = _release(extra={"service.py": _fake_service("2.3.0")})
    su.running_version = lambda port: "2.3.0"
    assert su.run(rel, here, say=lambda _: None, pip=False)
    assert su.installed_version(here) == "2.3.0" and not (here / su.MARKER).exists()
    assert su.read_status(here)["state"] == "done"


def test_run_rolls_back_when_the_new_version_does_not_answer():
    here = _installed(None)                            # a 2.2 install, from before version.py
    (here / "service.py").write_text(_fake_service(None))
    rel = _release(extra={"service.py": _fake_service(None)})
    su.running_version = lambda port: None             # the new version never comes up
    assert not su.run(rel, here, say=lambda _: None, pip=False)
    assert (here / "agent.py").read_text() == "print('old agent')\n" and not (here / "version.py").exists()
    assert su.read_status(here)["state"] == "rolled back"
    assert json.loads((here / "profiles.json").read_text())["profiles"]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} server update tests passed")
