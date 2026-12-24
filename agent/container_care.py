"""Container versions (2026-12-19, owner's picks): lock every container to the exact version that runs, show what changed before
an update, go back with one tap, and look for known security holes.

How: each service's version is written as a digest into `docker-compose.override.yml` next to its compose file (Docker reads
that by itself). The owner's own compose file is never changed. The last versions stay on disk under the tag homelab-keep/..."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "container-care.json"
TOOL = CONFIG_PATH.parent.parent / "tools" / "bin" / "grype"
HEAD = "# Written by Homelab (Container care). Delete this file to let the versions float again.\n"
DATA = re.compile(r"postgres|mariadb|mysql|mongo|immich|paperless|forgejo|nextcloud|romm", re.I)     # going back may not read newer data
_lock = threading.Lock()
_busy: dict[str, str] = {}


def _st() -> dict[str, Any]:
    d = jsonfile.load(STATE, {}) or {}
    for k in ("old", "new", "holes"):
        d.setdefault(k, {})
    return d


def _docker(*a: str, timeout: int = 60) -> str:
    p = subprocess.run(["docker", *a], capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        raise ValueError((p.stderr or p.stdout).strip()[-300:] or "Docker did not answer")
    return p.stdout


def _image(ref: str) -> dict[str, Any]:
    d = json.loads(_docker("image", "inspect", ref))[0]
    lab = (d.get("Config") or {}).get("Labels") or {}
    return {"id": d["Id"], "digest": (d.get("RepoDigests") or [""])[0], "made": str(d.get("Created", ""))[:10],
            "version": lab.get("org.opencontainers.image.version") or lab.get("build_version", "").split(" ")[-1] or "", "source": lab.get("org.opencontainers.image.source", "")}


def containers() -> list[dict[str, Any]]:
    """Every container that came from a compose file."""
    ids = _docker("ps", "-aq").split()
    out = []
    for c in json.loads(_docker("inspect", *ids)) if ids else []:
        lab = c["Config"].get("Labels") or {}
        folder, svc = lab.get("com.docker.compose.project.working_dir", ""), lab.get("com.docker.compose.service", "")
        if folder and svc and Path(folder).is_dir():
            out.append({"name": c["Name"].lstrip("/"), "service": svc, "dir": folder, "files": lab.get("com.docker.compose.project.config_files", ""),
                        "project": lab.get("com.docker.compose.project", ""), "ref": c["Config"]["Image"], "image": c["Image"], "state": c["State"]["Status"]})
    return sorted(out, key=lambda x: x["name"])


# ------------------------------------------------------------------ the lock file
def lock_file(c: dict[str, Any]) -> Path:
    return Path(c["dir"]) / "docker-compose.override.yml"


def locked(c: dict[str, Any]) -> str:
    """The digest this service is locked to, or ""."""
    import yaml
    try:
        d = yaml.safe_load(lock_file(c).read_text()) or {}
        ref = str(((d.get("services") or {}).get(c["service"]) or {}).get("image") or "")
        return ref if "@sha256:" in ref else ""
    except (OSError, yaml.YAMLError):
        return ""


def write_lock(c: dict[str, Any], ref: str) -> None:
    import yaml
    p = lock_file(c)
    text = p.read_text() if p.exists() else ""
    if text and not text.startswith(HEAD):
        raise ValueError(f"{p} is your own file; add this line to it yourself: {c['service']} image {ref}")
    d = yaml.safe_load(text) or {}
    svc = d.setdefault("services", {})
    if ref:
        svc.setdefault(c["service"], {})["image"] = ref
    else:
        svc.pop(c["service"], None)
    if svc:
        t = p.with_name(p.name + ".tmp")
        t.write_text(HEAD + yaml.safe_dump(d, sort_keys=True))
        os.replace(t, p)
    else:
        p.unlink(missing_ok=True)


def base_ref(c: dict[str, Any]) -> str:
    """The name in the owner's own compose file (`lscr.io/linuxserver/sonarr:latest`): where newer versions come from."""
    own = [f for f in c["files"].split(",") if f and Path(f).name != lock_file(c).name] or [str(Path(c["dir"]) / "docker-compose.yml")]
    args = [x for f in own for x in ("-f", f)]
    d = json.loads(_docker("compose", "--project-directory", c["dir"], *args, "config", "--format", "json"))
    return str(d["services"][c["service"]]["image"])


def _get(name: str) -> dict[str, Any]:
    c = next((x for x in containers() if x["name"] == name), None)
    if c is None:
        raise ValueError("no such container (or it has no compose file)")
    return c


def _up(c: dict[str, Any]) -> None:
    own = [f for f in c["files"].split(",") if f and Path(f).exists()]
    if lock_file(c).exists() and str(lock_file(c)) not in own:
        own.append(str(lock_file(c)))
    own = [f for f in own if Path(f).exists()]
    _docker("compose", "-p", c["project"], "--project-directory", c["dir"], *[x for f in own for x in ("-f", f)], "up", "-d", "--no-deps", c["service"], timeout=600)


def _remember(name: str, img: dict[str, Any]) -> None:
    with _lock:
        d = _st()
        keep = [x for x in d["old"].get(name, []) if x["digest"] != img["digest"]]
        d["old"][name] = ([{**img, "t": int(time.time())}] + keep)[:3]
        jsonfile.save(STATE, d)
    try:      # keeps it from being cleaned away
        _docker("tag", img["id"], f"homelab-keep/{re.sub(r'[^a-z0-9_.-]', '-', name.lower())}:{img['id'][7:19]}")
    except (ValueError, OSError, subprocess.SubprocessError):
        pass


def lock_all() -> dict[str, Any]:
    """Write down the version that runs now for every container. Nothing is restarted."""
    done, skipped = 0, []
    for c in containers():
        try:
            img = _image(c["image"])
            if not img["digest"]:
                skipped.append(f"{c['name']}: built here")
                continue
            if locked(c) != img["digest"]:
                write_lock(c, img["digest"])
            done += 1
        except (ValueError, OSError) as e:
            skipped.append(f"{c['name']}: {e}"[:120])
    return {"locked": done, "skipped": skipped, "message": f"{done} containers are locked to the version they run now." + (f" Not locked: {'; '.join(skipped)}" if skipped else "")}


def unlock(name: str) -> dict[str, Any]:
    write_lock(_get(name), "")
    return {"message": f"{name} is not locked any more."}


# ------------------------------------------------------------------ what changed
def _repo(source: str, ref: str) -> str:
    m = re.search(r"github\.com/([\w.-]+/[\w.-]+)", source or "")
    if m:
        return m[1].removesuffix(".git")
    m = re.match(r"ghcr\.io/([\w.-]+/[\w.-]+)", ref)
    return m[1].split(":")[0] if m else ""


def notes(repo: str, old: str, new: str, get: Any = None) -> list[dict[str, str]]:
    """The release notes between two versions, newest first (at most 6)."""
    def fetch(url: str) -> Any:  # noqa: ANN401
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "homelab", "Accept": "application/vnd.github+json"}), timeout=15) as r:
            return json.loads(r.read(3_000_000))
    rows = (get or fetch)(f"https://api.github.com/repos/{repo}/releases?per_page=30")
    plain = lambda v: re.sub(r"^[^\d]*", "", str(v or "")).split("-")[0]  # noqa: E731
    out = []
    for r in rows:
        if r.get("draft") or r.get("prerelease"):
            continue
        if plain(old) and plain(r.get("tag_name")) == plain(old):
            break
        body = re.sub(r"<!--.*?-->|!\[[^\]]*\]\([^)]*\)|<[^>]+>", "", str(r.get("body") or ""), flags=re.S)
        body = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", re.sub(r"[*#`]+", "", body))
        out.append({"title": str(r.get("name") or r.get("tag_name")), "date": str(r.get("published_at", ""))[:10], "text": re.sub(r"\n\s*\n+", "\n", body).strip()[:1500]})
        if len(out) >= 6 or not plain(old):
            break
    return out


def look(name: str) -> dict[str, Any]:
    """Fetch the newest version next to the running one and say what changed. The container keeps running."""
    c = _get(name)
    ref = base_ref(c)
    if "@sha256:" in ref:
        raise ValueError("your compose file itself names one exact version")
    now = _image(c["image"])
    _docker("pull", "-q", ref, timeout=1800)
    new = _image(ref)
    row: dict[str, Any] = {"name": name, "ref": ref, "t": int(time.time()), "newer": new["id"] != now["id"], "from": now["version"] or now["made"], "to": new["version"] or new["made"], "digest": new["digest"], "notes": []}
    if row["newer"]:
        repo = _repo(new["source"], ref)
        try:
            row["notes"] = notes(repo, now["version"], new["version"]) if repo else []
        except (OSError, ValueError):
            pass
        if not row["notes"]:
            row["notes"] = [{"title": f"{row['from']} to {row['to']}", "date": new["made"], "text": "This project publishes no notes that could be read." + (f" See github.com/{repo}/releases" if repo else "")}]
        if DATA.search(ref):
            row["warn"] = "It keeps data of its own. After an update the old version may not be able to read it: make a backup first."
    with _lock:
        d = _st()
        d["new"][name] = row
        jsonfile.save(STATE, d)
    return row


def update(name: str) -> dict[str, Any]:
    """Switch to the version `look` showed - exactly that one."""
    row = _st()["new"].get(name) or {}
    if not row.get("newer"):
        raise ValueError("look for a newer version first")
    return _switch(name, row["digest"], f"{name} now runs {row['to']}.")


def back(name: str) -> dict[str, Any]:
    old = _st()["old"].get(name) or []
    if not old:
        raise ValueError("no earlier version is kept for it")
    return _switch(name, old[0]["digest"], f"{name} is back on {old[0]['version'] or old[0]['made']}.", forget=old[0]["digest"])


def _switch(name: str, digest: str, said: str, forget: str = "") -> dict[str, Any]:
    c = _get(name)
    now = _image(c["image"])
    was = locked(c)
    me = _docker("inspect", "--format", "{{.Id}}", name).strip()
    users = [x["Name"].lstrip("/") for x in json.loads(_docker("inspect", *_docker("ps", "-aq").split())) if x["HostConfig"]["NetworkMode"] == f"container:{me}"]
    if users:
        raise ValueError(f"{', '.join(users)} use its network and would lose it; update this one on the computer, together with them")
    write_lock(c, digest)
    try:
        _up(c)
        for _ in range(20):           # it has to stay up for a while
            time.sleep(1)
            st = json.loads(_docker("inspect", name))[0]
            if st["State"]["Status"] in ("exited", "dead") or st.get("RestartCount", 0) > 1:
                raise ValueError("it stopped right after starting")
    except (ValueError, OSError, subprocess.SubprocessError) as e:  # a pull that takes too long also has to go back
        write_lock(c, was or now["digest"])
        _up(c)
        raise ValueError(f"It did not start, so the old version is running again: {e}") from None
    _remember(name, now)
    with _lock:
        d = _st()
        d["new"].pop(name, None)
        if forget:
            d["old"][name] = [x for x in d["old"].get(name, []) if x["digest"] != forget]
        jsonfile.save(STATE, d)
    return {"message": said}


def run(name: str, what: str) -> dict[str, Any]:
    """look | update | back in the background, one at a time per container."""
    if _busy.get(name, "").endswith("…"):
        return {"message": _busy[name]}
    fn = {"look": look, "update": update, "back": back}[what]
    _busy[name] = {"look": "Looking for a newer version…", "update": "Updating…", "back": "Going back…"}[what]

    def go() -> None:
        try:
            r = fn(name)
            _busy[name] = r.get("message") or ("A newer version is ready." if r.get("newer") else "It is the newest version.")
        except Exception as e:  # noqa: BLE001
            _busy[name] = f"Stopped: {e}"[:300]
    threading.Thread(target=go, name=f"care-{name}", daemon=True).start()
    return {"message": _busy[name] + " This page shows the result."}


# ------------------------------------------------------------------ known security holes (Grype, anchore/grype)
def tool() -> str:
    """The Grype program, downloaded once from its GitHub page and compared with the published checksum."""
    if TOOL.exists():
        return str(TOOL)
    get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "homelab"}), timeout=120).read()  # noqa: E731
    rel = json.loads(get("https://api.github.com/repos/anchore/grype/releases/latest"))
    ver = rel["tag_name"].lstrip("v")
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[os.uname().machine]
    base, name = f"https://github.com/anchore/grype/releases/download/v{ver}/", f"grype_{ver}_linux_{arch}.tar.gz"
    body = get(base + name)
    want = next(ln.split()[0] for ln in get(f"{base}grype_{ver}_checksums.txt").decode().splitlines() if ln.endswith(" " + name))
    if hashlib.sha256(body).hexdigest() != want:
        raise ValueError("the download did not match its checksum")
    import io
    import tarfile
    with tarfile.open(fileobj=io.BytesIO(body)) as t:
        data = t.extractfile("grype").read()  # type: ignore[union-attr]
    TOOL.parent.mkdir(parents=True, exist_ok=True)
    tmp = TOOL.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.chmod(0o755)
    os.replace(tmp, TOOL)
    return str(TOOL)


def count_holes(report: dict[str, Any]) -> dict[str, Any]:
    seen: dict[str, dict[str, str]] = {}
    for m in report.get("matches") or []:
        v, a = m["vulnerability"], m["artifact"]
        if v.get("severity") in ("Critical", "High"):
            fix = ", ".join((v.get("fix") or {}).get("versions") or [])
            seen[f"{v['id']}:{a['name']}"] = {"id": v["id"], "in": f"{a['name']} {a.get('version', '')}".strip(), "level": v["severity"], "fix": fix}
    rows = sorted(seen.values(), key=lambda x: (x["level"] != "Critical", not x["fix"], x["id"]))
    return {"critical": sum(r["level"] == "Critical" for r in rows), "high": sum(r["level"] == "High" for r in rows), "fixable": sum(bool(r["fix"]) for r in rows), "top": rows[:12]}


def job_holes(only_old_s: float = 6 * 86400) -> dict[str, Any]:
    """One image after the other, at low priority, while nobody reads, watches or plays."""
    import manga_care
    exe, done = tool(), 0
    env = {**os.environ, "GRYPE_CHECK_FOR_APP_UPDATE": "false", "GRYPE_DB_CACHE_DIR": str(TOOL.parent.parent / "grype-db"), "GOMEMLIMIT": "900MiB", "GOMAXPROCS": "2"}
    cs = containers()
    for image in sorted({c["image"] for c in cs}):
        if time.time() - float((_st()["holes"].get(image) or {}).get("t", 0)) < only_old_s:
            continue
        while manga_care._watching():
            time.sleep(60)
        try:
            p = subprocess.run(["nice", "-n", "19", "ionice", "-c3", exe, f"docker:{image}", "-o", "json", "-q"], capture_output=True, timeout=1800, env=env)
            found = count_holes(json.loads(p.stdout)) if p.returncode == 0 else {"error": p.stderr.decode(errors="replace")[-200:]}
        except (ValueError, subprocess.TimeoutExpired) as e:  # one odd image must not end the round for the others
            found = {"error": str(e)[:200]}
        row = {"t": int(time.time()), **found}
        with _lock:
            d = _st()
            d["holes"] = {k: v for k, v in d["holes"].items() if k in {c["image"] for c in cs}}
            d["holes"][image] = row
            jsonfile.save(STATE, d)
        done += 1
    return {"checked": done}


# ------------------------------------------------------------------ for the page
def listing() -> dict[str, Any]:
    d = _st()
    rows = []
    for c in containers():
        lk, h, n, old = locked(c), d["holes"].get(c["image"]) or {}, d["new"].get(c["name"]) or {}, d["old"].get(c["name"]) or []
        holes = "not checked yet" if not h else "check failed" if h.get("error") else f"{h['critical']} critical and {h['high']} serious holes, {h['fixable']} with a fix" if h["critical"] + h["high"] else "no serious holes known"
        line = ["locked" if lk else "not locked", holes]
        if n.get("newer"):
            line.append(f"newer: {n['from']} to {n['to']}")
        if old:
            line.append(f"can go back to {old[0]['version'] or old[0]['made']}")
        rows.append({"name": c["name"], "line": " · ".join(line), "busy": _busy.get(c["name"], ""), "locked": bool(lk)})
    return {"rows": rows, "line": f"{sum(r['locked'] for r in rows)} of {len(rows)} locked"}


def detail(name: str) -> dict[str, Any]:
    c, d = _get(name), _st()
    n, h = d["new"].get(name) or {}, d["holes"].get(c["image"]) or {}
    img = _image(c["image"])
    return {"name": name, "version": img["version"] or img["made"], "made": img["made"], "image": c["ref"].split("@")[0], "locked": "yes" if locked(c) else "no", "state": _busy.get(name) or c["state"],
            "to": n.get("to", "") if n.get("newer") else "not looked yet" if not n else "this is the newest", "warn": n.get("warn", ""), "notes": n.get("notes") or [],
            "old": d["old"].get(name) or [], "holes": h.get("top") or [], "holes_line": h.get("error") or (f"{h['critical']} critical, {h['high']} serious" if h else "not checked yet")}
