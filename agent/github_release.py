"""New versions from GitHub: look at the newest release of a repository and fetch its server package.

The package (homelab-<version>.zip, made by tools/make_release.py) carries the server and the phone, watch, desktop and
handheld apps, so one update brings all of them and they always fit together. It is checked twice: against the release's
SHA256SUMS here and against its own list in server_update.unpack. Standard library only."""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonfile
import server_update
from version import GITHUB_REPO, __version__

API = "https://api.github.com"
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
KEEP = 3600     # GitHub allows 60 questions an hour without an account


class GithubError(Exception):
    """The message is meant for the person asking."""


def clean_repo(text: str) -> str:
    """'https://github.com/someone/homelab/releases' or 'someone/homelab' -> 'someone/homelab'."""
    parts = re.sub(r"^(https?://)?(www\.)?github\.com/", "", text.strip()).strip("/").split("/")
    repo = "/".join(parts[:2]).removesuffix(".git")
    if not REPO.match(repo) or repo.endswith(("/.", "/..")):
        raise GithubError("write it as name/project, like on github.com")
    return repo


def _open(url: str, timeout: float = 20) -> Any:  # noqa: ANN401
    if not url.startswith("https://") and not url.startswith(API + "/"):
        raise GithubError("GitHub gave an address that is not secure")
    req = urllib.request.Request(url, headers={"User-Agent": "homelab-updater", "Accept": "application/vnd.github+json, */*"})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise GithubError({404: "nothing there: is the project public, and does it have a release?",
                           403: "GitHub wants a pause, try again in an hour",
                           429: "GitHub wants a pause, try again in an hour"}.get(e.code, f"GitHub answered {e.code}")) from None
    except OSError as e:
        raise GithubError(f"GitHub can't be reached ({getattr(e, 'reason', e)})") from None


class Releases:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._seen: tuple[float, str, dict[str, Any]] | None = None

    @property
    def repo(self) -> str:
        return str((jsonfile.load(self.path, {}) or {}).get("repo") or GITHUB_REPO)

    def set_repo(self, text: str) -> str:
        repo = clean_repo(text) if text.strip() else ""
        jsonfile.save(self.path, {"repo": repo}, indent=1, private=False)
        self._seen = None
        return self.repo

    def latest(self, fresh: bool = False) -> dict[str, Any]:
        """{version, notes, page, package, sums} of the newest release."""
        repo = self.repo
        if not repo:
            raise GithubError("no GitHub project is set yet")
        if not fresh and self._seen and self._seen[1] == repo and time.time() - self._seen[0] < KEEP:
            return self._seen[2]
        with _open(f"{API}/repos/{repo}/releases/latest") as r:
            try:
                d = json.loads(r.read(4 << 20))
            except ValueError:
                raise GithubError("GitHub's answer could not be read") from None
        files = {str(a.get("name")): str(a.get("browser_download_url")) for a in d.get("assets") or []}
        name = next((n for n in files if re.fullmatch(r"homelab-\d[\w.+-]*\.zip", n)), "")
        out = {"version": name[8:-4] or str(d.get("tag_name") or "").lstrip("v"), "notes": str(d.get("body") or "")[:4000],
               "page": str(d.get("html_url") or ""), "package": name, "url": files.get(name, ""), "sums": files.get("SHA256SUMS", "")}
        self._seen = (time.time(), repo, out)
        return out

    def state(self, fresh: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {"repo": self.repo, "current": __version__, "latest": "", "newer": False, "notes": "", "error": ""}
        if out["repo"]:
            try:
                r = self.latest(fresh)
                out.update(latest=r["version"], notes=r["notes"], page=r["page"],
                           newer=bool(r["package"]) and server_update.vtuple(r["version"]) > server_update.vtuple(__version__))
                if not r["package"]:
                    out["error"] = "the newest release has no server package"
            except GithubError as e:
                out["error"] = str(e)
        return out

    def fetch(self, dest: Path) -> Path:
        """Download the newest package to `dest`; it is only there when its checksum is right."""
        r = self.latest(fresh=True)
        if not r["package"] or not r["sums"]:
            raise GithubError("the newest release has no server package with a SHA256SUMS file")
        with _open(r["sums"]) as f:
            sums = dict(reversed(ln.split(maxsplit=1)) for ln in f.read(1 << 20).decode("utf-8", "replace").splitlines() if len(ln.split()) == 2)
        want = sums.get(r["package"], "").lower()
        part, h, n = dest.with_suffix(".part"), hashlib.sha256(), 0
        try:
            with _open(r["url"], 60) as f, open(part, "wb") as o:
                while block := f.read(1 << 20):
                    n += len(block)
                    if n > server_update.ZIP_MAX_BYTES:
                        raise GithubError("the package is too big")
                    h.update(block)
                    o.write(block)
            if not want or h.hexdigest() != want:
                raise GithubError("the download arrived damaged, try again")
            part.replace(dest)
        except OSError as e:
            raise GithubError(f"the download stopped ({e})") from None
        finally:
            part.unlink(missing_ok=True)
        return dest
