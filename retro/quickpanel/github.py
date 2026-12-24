#!/usr/bin/python3
"""New versions of the panel and of Homelab Home from GitHub.

  github.py fetch [now]   the folder with a newer, complete panel, or nothing
  github.py home [now]    the same for Homelab Home
  github.py check         one line for each: "panel<tab>new|same|off|error<tab>text"

The projects are in the file REPO, one a line ("name/project"): first the panel, then Homelab Home. `repo=` and `homerepo=` in
~/.config/quickpanel/conf replace them, `autoupdate=0` there stops the daily look. A release has a small file "<name>.version" beside the
package, so nothing big is downloaded when there is nothing new. Every file has to match SHA256SUMS before anything is used."""
import hashlib, io, json, os, re, shutil, sys, time, urllib.error, urllib.request, zipfile  # noqa: E401
from pathlib import Path
HERE = Path(__file__).resolve().parent
API = os.environ.get("QP_GITHUB", "https://api.github.com")
OUT = Path(os.environ.get("QP_NEW", "/var/tmp/quickpanel-github"))
CONF = Path(os.environ.get("QP_CONF", "/home/ark/.config/quickpanel/conf"))
HOME_APP = Path(os.environ.get("QP_HOMEAPP", "/home/ark/homelab-home"))
# what: (line in REPO, its own line in conf, folder in the package, package, where it is installed)
WHAT = {"panel": (0, "repo", "quickpanel", "quickpanel-dArkOS.zip", HERE),
        "home": (1, "homerepo", "homelab-home", "homelab-home-dArkOS.zip", HOME_APP)}
DAY, MOST = 86400, 64 << 20


def conf(key):
    m = re.search(rf"^{key}=(.*)$", CONF.read_text(), re.M) if CONF.exists() else None
    return m.group(1).strip() if m else ""


def repo(what):
    line, key = WHAT[what][:2]
    lines = (HERE / "REPO").read_text().split("\n") if (HERE / "REPO").exists() else []
    name = conf(key) or (lines[line].strip() if len(lines) > line else "")
    return name if re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", name) else ""


def number(text):
    return int(text) if re.fullmatch(r"\d{1,14}", text.strip()) else 0


def version(folder):
    try:
        return number((folder / "VERSION").read_text())
    except OSError:
        return 0


def get(url, most):
    if not url.startswith(("https://", API + "/")):
        raise ValueError("not a secure address")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "quickpanel-updater"}), timeout=20) as r:
        data = r.read(most + 1)
    if len(data) > most:
        raise ValueError("too big")
    return data


def newest(what):
    """(version, address of the package) of the newest release; (0, "") when it has no package."""
    package = WHAT[what][3]
    release = json.loads(get(f"{API}/repos/{repo(what)}/releases/latest", 4 << 20))
    files = {a.get("name"): a.get("browser_download_url", "") for a in release.get("assets", [])}
    v = files.get(WHAT[what][2] + ".version")
    return (number(get(v, 100).decode("ascii", "replace")) if v else 0, files.get(package, ""))


def complete(folder):
    lines = (folder / "SHA256SUMS").read_text().splitlines()
    for line in lines:
        digest, name = line.split(maxsplit=1)
        if hashlib.sha256((folder / name.lstrip("*")).read_bytes()).hexdigest() != digest:
            return False
    return bool(lines)


def fetch(what, now=False):
    asked, folder = OUT / f"asked.{what}", WHAT[what][2]
    if not repo(what):
        return ""
    if not now and (conf("autoupdate") == "0" or asked.exists() and 0 <= time.time() - asked.stat().st_mtime < DAY):
        return ""
    OUT.mkdir(parents=True, exist_ok=True)
    v, url = newest(what)
    asked.touch()
    have = version(WHAT[what][4])
    if not url or v <= have:
        return ""
    new = OUT / folder
    shutil.rmtree(new, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(get(url, MOST))) as z:
        if sum(i.file_size for i in z.infolist()) > 4 * MOST:
            raise ValueError("too big")
        for i in z.infolist():
            parts = i.filename.split("/")
            if i.is_dir() or parts[0] != folder:
                continue
            if ".." in parts or "\\" in i.filename:
                raise ValueError("a strange file in the package")
            to = OUT.joinpath(*parts)
            to.parent.mkdir(parents=True, exist_ok=True)
            to.write_bytes(z.read(i))
    if version(new) > have and complete(new):
        return str(new)
    shutil.rmtree(new, ignore_errors=True)
    raise ValueError("the package is damaged")


def check():
    for what, w in WHAT.items():
        if not repo(what) or what == "home" and not version(w[4]):
            print(f"{what}\toff\t")
            continue
        try:
            v, url = newest(what)
            print(f"{what}\t{'new' if url and v > version(w[4]) else 'same'}\t{v}")
        except urllib.error.HTTPError as e:
            print(f"{what}\terror\t{'Its GitHub page was not found' if e.code == 404 else f'GitHub answered {e.code}'}")
        except Exception:  # noqa: BLE001 - most often: no internet
            print(f"{what}\terror\tGitHub did not answer")


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["check"]:
            check()
        else:
            print(fetch("home" if sys.argv[1:2] == ["home"] else "panel", "now" in sys.argv[2:]))
    except Exception as e:  # noqa: BLE001 - no internet is normal; the old version stays
        sys.exit(f"quickpanel: GitHub: {e}")
