"""Updates from GitHub, against a pretend GitHub on this computer: the server's package and the quick panel's."""

import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

import github_release
import server_update
from version import __version__

T = Path(tempfile.mkdtemp())
FILES: dict[str, bytes] = {}
ASKED: list[str] = []


class Fake(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        ASKED.append(self.path)
        data = FILES.get(self.path)
        self.send_response(200 if data is not None else 404)
        self.send_header("Content-Length", str(len(data or b"")))
        self.end_headers()
        self.wfile.write(data or b"")

    def log_message(self, *a: object) -> None:
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
API = github_release.API = f"http://127.0.0.1:{srv.server_port}"


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def release(repo: str, version: str, files: dict[str, bytes]) -> None:
    for n, b in files.items():
        FILES["/dl/" + n] = b
    FILES[f"/repos/{repo}/releases/latest"] = json.dumps({
        "tag_name": "v" + version, "body": "What is new", "html_url": "https://github.com/x",
        "assets": [{"name": n, "browser_download_url": f"{API}/dl/{n}"} for n in files]}).encode()


def package(version: str) -> bytes:
    top, buf = f"homelab-{version}", io.BytesIO()
    inside = {"agent/agent.py": b"print('new')\n", "agent/version.py": f'__version__ = "{version}"\n'.encode(),
              "retro/pushed/retro-gui.py": b"new app\n", "retro/pushed/same.txt": b"same\n"}
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in inside.items():
            z.writestr(f"{top}/{n}", b)
        z.writestr(f"{top}/SHA256SUMS", "".join(f"{sha(b)}  {n}\n" for n, b in inside.items()))
    return buf.getvalue()


def refused(what: str, f: object, *a: object) -> None:
    try:
        f(*a)  # type: ignore[operator]
    except github_release.GithubError as e:
        assert what in str(e), e
    else:
        raise AssertionError(f"not refused: {what}")


# --- the name of the project
for text in ("https://github.com/someone/homelab/releases", "someone/homelab", "github.com/someone/homelab.git"):
    assert github_release.clean_repo(text) == "someone/homelab", text
for bad in ("someone", "https://example.com/a/b", "a/..", "a b/c", "-a/b"):
    refused("name/project", github_release.clean_repo, bad)

# --- the server's package
R = github_release.Releases(T / "github.json")
if not R.repo:
    assert R.state()["error"] == "" and not ASKED  # nothing set: nobody is asked
R.set_repo("someone/homelab")
assert "nothing there" in R.state()["error"]
new = package("99.1.0")
sums = f"{sha(new)}  homelab-99.1.0.zip\n".encode()
release("someone/homelab", "99.1.0", {"homelab-desktop-99.1.0.zip": b"x", "homelab-99.1.0.zip": new, "SHA256SUMS": sums})
s = R.state(fresh=True)
assert s["newer"] and s["latest"] == "99.1.0" and s["current"] == __version__ and not s["error"], s
n = len(ASKED)
R.state()
assert len(ASKED) == n, "asked again within the hour"
src = server_update.unpack(R.fetch(T / "p.zip"), T / "u")
assert server_update.read_version(src) == "99.1.0"
FILES["/dl/homelab-99.1.0.zip"] = new[:-1] + b"?"
refused("damaged", R.fetch, T / "p2.zip")
assert not (T / "p2.zip").exists() and not (T / "p2.part").exists()
release("someone/homelab", "0.1", {"homelab-0.1.zip": package("0.1"), "SHA256SUMS": b""})
assert not R.state(fresh=True)["newer"]
refused("damaged", R.fetch, T / "p3.zip")
refused("not secure", github_release._open, "http://example.com/x")

# --- the handhelds' apps that come with it
live = T / "retro" / "pushed"
live.mkdir(parents=True)
(live / "retro-gui.py").write_text("old app\n")
(live / "same.txt").write_text("same\n")
(live / "mine.txt").write_text("mine\n")
said: list[str] = []
server_update._publish_retro(src.parent / "retro/pushed", live, said.append)
assert (live / "retro-gui.py").read_text() == "new app\n" and (live / "mine.txt").exists() and "1 files" in said[0], said
assert zipfile.ZipFile(live.parent / "pushed-before-update.zip").read("retro-gui.py") == b"old app\n"

# --- the quick panel on a console
Q = Path(__file__).resolve().parent.parent / "retro" / "quickpanel"
if (Q / "github.py").exists() and os.name == "posix":
    home, out, conf = T / "panel", T / "out", T / "conf"
    (home / "plugins/mine").mkdir(parents=True)
    (home / "plugins/mine/run").write_text("#!/bin/sh\n")
    for f in ("github.py", "update.sh"):
        shutil.copy(Q / f, home / f)
    (home / "VERSION").write_text("5\n")
    (home / "qp").write_text("old")
    conf.write_text("repo=someone/panel\n")
    env = {**os.environ, "QP_GITHUB": API, "QP_NEW": str(out), "QP_CONF": str(conf), "QP_HOME": str(home)}

    def panel(version: int, damaged: bool = False) -> None:
        inside = {"qp": b"new", "VERSION": f"{version}\n".encode(), "plugins/a/run": b"#!/bin/sh\n", "store/b/run": b"#!/bin/sh\n",
                  "update.sh": (Q / "update.sh").read_bytes(), "github.py": (Q / "github.py").read_bytes()}
        listed = "".join(f"{sha(b)}  {n}\n" for n, b in inside.items())
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, b in inside.items():
                z.writestr("quickpanel/" + name, b"broken" if damaged and name == "qp" else b)
            z.writestr("quickpanel/SHA256SUMS", listed)
            z.writestr("Install Quick Panel.sh", "#!/bin/sh\n")
        release("someone/panel", str(version), {"quickpanel-dArkOS.zip": buf.getvalue(), "quickpanel.version": str(version).encode()})

    def update() -> tuple[int, str, str]:
        shutil.rmtree(out, ignore_errors=True)  # a day later
        r = subprocess.run(["sh", str(home / "update.sh")], env=env, capture_output=True, text=True, timeout=30)
        return r.returncode, (home / "qp").read_text(), r.stdout + r.stderr

    panel(4)
    assert update()[:2] == (0, "old"), "went back to an older one"
    panel(6, damaged=True)
    r = update()
    assert r[:2] == (0, "old"), r
    panel(7)
    r = update()
    assert r[:2] == (10, "new"), r
    assert (home / "plugins/mine/run").exists(), "the user's own plugin is gone"
    n = len(ASKED)
    subprocess.run(["sh", str(home / "update.sh")], env=env, capture_output=True, timeout=30)
    assert len(ASKED) == n, "asked twice in a day"

srv.shutdown()
shutil.rmtree(T)
print("github ok")
sys.exit(0)
