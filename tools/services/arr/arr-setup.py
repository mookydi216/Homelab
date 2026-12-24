#!/usr/bin/env python3
"""Configure Prowlarr + Radarr (+ Sonarr / Lidarr when running) through their APIs. Safe to run again.

  python3 arr-setup.py [--env ~/services/integrations.env] [--creds ~/services/credentials.txt]

- reads each app's API key from ./<app>/config.xml
- login: Forms, user ARR_USER (env, default: your Linux user), one generated password for all four (kept in credentials.txt as ARR_PASSWORD)
- qBittorrent (host.docker.internal:8085, login from integrations.env QBIT_USER/QBIT_PASSWORD) as download client,
  categories movies / tv / music (qBittorrent saves them under ~/Downloads/torrents/<category>; the "tv" category is
  created if missing)
- root folders: Radarr /movies (= ~/Movies), Sonarr /tv (= ~/TV), Lidarr /music (= ~/Music); renaming on
- Prowlarr: Radarr / Sonarr / Lidarr added as apps (full sync), so indexers added in Prowlarr reach them by themselves;
  every public indexer verified on this server (film / TV / anime / comics / books / audiobooks / magnet sites) is added
  idempotently; indexers added in Prowlarr sync to the apps automatically. No private tracker or login is configured.
- appends RADARR_URL / RADARR_API_KEY ... to integrations.env (agent: `agent.py integrations-import <envfile>`)
"""

from __future__ import annotations

import argparse
import copy
import getpass
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

ARR_USER = os.environ.get("ARR_USER") or getpass.getuser()

HERE = Path(__file__).resolve().parent
APPS = {  # name: (port, api version, container url)
    "prowlarr": (9696, "v1"), "radarr": (7878, "v3"), "sonarr": (8989, "v3"), "lidarr": (8686, "v1"),
}
QBIT_CATEGORY = {"radarr": ("movieCategory", "movies"), "sonarr": ("tvCategory", "tv"), "lidarr": ("musicCategory", "music")}
ROOT = {"radarr": "/movies", "sonarr": "/tv", "lidarr": "/music"}

# Public indexers verified as reachable from this server (2026-11-28). Re-running the installer adds only the missing
# ones and only fixes the fields we manage; it never touches a private tracker, an owner login, or a custom indexer.
# The new group covers films/TV (torrent9), anime (SubsPlease, mikan, tokyotosho) and comics/books (comicat).
# Sites that failed their own Prowlarr reachability check (Anidex, ebookbay, torrentdownloads, btetree, KAT,
# torrentsome, damagnet, the cookie-only trackers) are deliberately NOT added.
PUBLIC_INDEXERS: dict[str, dict[str, object]] = {
    "1337x": {"baseUrl": "https://1337x.to/", "torrentBaseSettings.seedRatio": 2},
    "Knaben": {"baseUrl": "https://knaben.org/", "torrentBaseSettings.seedRatio": 2},
    "TorrentsCSV": {"baseUrl": "https://torrents-csv.com/"},
    "animetosho-xyz": {"baseUrl": "https://animetosho.net/"},
    "bangumi-moe": {"baseUrl": "https://bangumi.moe/"},
    "eztv": {"baseUrl": "https://eztv1.xyz/", "torrentBaseSettings.seedRatio": 2},
    "internetarchive": {"baseUrl": "https://archive.org/", "torrentBaseSettings.seedRatio": 2,
                        "noMagnet": True, "sort": 0},
    "limetorrents": {"baseUrl": "https://limetorrents.proxyninja.org/", "torrentBaseSettings.seedRatio": 2},
    "magnetcat": {"baseUrl": "https://magnetcatcat.com/"},
    "magnetdownload": {"baseUrl": "https://www.magnetdownload.com/"},
    "nipponsei": {"baseUrl": "https://nipponsei.minglong.org/"},
    "nyaasi": {"baseUrl": "https://nyaa.si/", "torrentBaseSettings.seedRatio": 2},
    "showrss": {"baseUrl": "https://showrss.info/"},
    "thepiratebay": {"baseUrl": "https://thepiratebay.org/", "torrentBaseSettings.seedRatio": 2},
    "yts": {"baseUrl": "https://yts.torrentsbay.org/", "torrentBaseSettings.seedRatio": 2},
    # Added 2026-11-28 after a bounded Prowlarr /indexer/test pass.
    "SubsPlease": {},
    "mikan": {},
    "tokyotosho": {},
    "torrent9": {},
    "comicat": {},
}


def env_file(path: Path) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip("'\"")
    return out


def append_env(path: Path, values: dict[str, str]) -> None:
    have = env_file(path)
    lines = [f"{k}={v}" for k, v in values.items() if have.get(k) != v]
    if not lines:
        return
    text = path.read_text() if path.exists() else ""
    # replace changed keys, append new ones
    for k, v in values.items():
        if k in have and have[k] != v:
            text = re.sub(rf"(?m)^{re.escape(k)}=.*$", f"{k}={v}", text)
            lines.remove(f"{k}={v}")
    if lines:
        text = text.rstrip("\n") + "\n" + "\n".join(lines) + "\n"
    path.write_text(text)
    os.chmod(path, 0o600)


class Api:
    def __init__(self, name: str) -> None:
        self.name = name
        self.port, self.ver = APPS[name]
        xml = (HERE / name / "config.xml").read_text()
        self.key = re.search(r"<ApiKey>([^<]+)</ApiKey>", xml).group(1)
        self.base = f"http://127.0.0.1:{self.port}/api/{self.ver}"

    def call(self, path: str, body=None, method: str | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"X-Api-Key": self.key, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=240) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{self.name} {method or ('POST' if data else 'GET')} {path}: {e.code} {e.read()[:400]!r}") from None
        return json.loads(raw) if raw.strip() else {}

    def up(self) -> bool:
        for _ in range(60):
            try:
                self.call("/system/status")
                return True
            except (OSError, RuntimeError):
                time.sleep(3)
        return False


def fill(schema: dict, values: dict) -> dict:
    for f in schema.get("fields", []):
        if f["name"] in values:
            f["value"] = values[f["name"]]
    return schema


def set_login(api: Api, user: str, password: str) -> None:
    host = api.call("/config/host")
    host.update(authenticationMethod="forms", authenticationRequired="enabled", username=user, password=password,
                passwordConfirmation=password)
    api.call(f"/config/host/{host['id']}", host, "PUT")


def qbit_category(qurl: str, user: str, password: str, name: str, path: str) -> None:
    jar = CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    hdr = {"Referer": qurl}
    op.open(urllib.request.Request(qurl + "/api/v2/auth/login", urllib.parse.urlencode({"username": user, "password": password}).encode(), hdr), timeout=15)
    cats = json.loads(op.open(urllib.request.Request(qurl + "/api/v2/torrents/categories", headers=hdr), timeout=15).read())
    if name not in cats:
        op.open(urllib.request.Request(qurl + "/api/v2/torrents/createCategory",
                                       urllib.parse.urlencode({"category": name, "savePath": path}).encode(), hdr), timeout=15)
        print(f"  qBittorrent: category {name} -> {path}")


def setup_app(api: Api, q: dict[str, str]) -> None:
    field, cat = QBIT_CATEGORY[api.name]
    clients = api.call("/downloadclient")
    if not any(c.get("implementation") == "QBittorrent" for c in clients):
        sch = next(s for s in api.call("/downloadclient/schema") if s["implementation"] == "QBittorrent")
        sch = fill(sch, {"host": "host.docker.internal", "port": 8085, "useSsl": False, "username": q["QBIT_USER"],
                         "password": q["QBIT_PASSWORD"], field: cat})
        sch.update(name="qBittorrent", enable=True, priority=1, removeCompletedDownloads=True, removeFailedDownloads=True)
        api.call("/downloadclient", sch)
        print(f"  {api.name}: download client qBittorrent (category {cat})")
    roots = api.call("/rootfolder")
    if not any(r["path"].rstrip("/") == ROOT[api.name] for r in roots):
        body = {"path": ROOT[api.name]}
        if api.name == "lidarr":
            qp = api.call("/qualityprofile")[0]["id"]
            mp = api.call("/metadataprofile")[0]["id"]
            body.update(name="Music", defaultQualityProfileId=qp, defaultMetadataProfileId=mp, defaultMonitorOption="all",
                        defaultNewItemMonitorOption="all", defaultTags=[])
        api.call("/rootfolder", body)
        print(f"  {api.name}: root folder {ROOT[api.name]}")
    naming = api.call("/config/naming")
    key = {"radarr": "renameMovies", "sonarr": "renameEpisodes", "lidarr": "renameTracks"}[api.name]
    if not naming.get(key):
        naming[key] = True
        api.call(f"/config/naming/{naming.get('id', 1)}", naming, "PUT")
        print(f"  {api.name}: renaming on")


def _field_values(fields: list[dict]) -> dict[str, object]:
    return {f.get("name"): f.get("value") for f in fields or [] if isinstance(f, dict) and f.get("name")}


def _indexer_body(schema: dict, managed: dict[str, object], existing: dict | None = None) -> dict:
    """Build the full Prowlarr indexer body. For an existing row we start from that row, so owner changes to fields we
    do not manage survive; for a new row we start from Prowlarr's own schema (no hard-coded API shape)."""
    body = copy.deepcopy(existing or schema)
    fields = copy.deepcopy(body.get("fields") or schema.get("fields") or [])
    have = _field_values(fields)
    for key, value in managed.items():
        if key in have:
            for f in fields:
                if f.get("name") == key:
                    f["value"] = value
        else:
            fields.append({"name": key, "value": value, "type": "hidden"})
    body["fields"] = fields
    body.update(name=str(schema.get("name") or (existing or {}).get("name") or "Indexer"),
                enable=True, priority=25, appProfileId=1)
    return body


def setup_prowlarr(p: Api, apps: dict[str, Api]) -> None:
    have = {a.get("implementation") for a in p.call("/applications")}
    schemas = {s["implementation"]: s for s in p.call("/applications/schema")}
    for name, api in apps.items():
        impl = name.capitalize()
        if impl in have or impl not in schemas:
            continue
        sch = fill(schemas[impl], {"prowlarrUrl": "http://prowlarr:9696", "baseUrl": f"http://{name}:{api.port}", "apiKey": api.key})
        sch.update(name=impl, syncLevel="fullSync")
        p.call("/applications", sch)
        print(f"  prowlarr: app {impl} (full sync)")

    indexer_schemas = {s.get("definitionName"): s for s in p.call("/indexer/schema")}
    current = p.call("/indexer")
    for definition, managed in PUBLIC_INDEXERS.items():
        schema = indexer_schemas.get(definition)
        if not schema:
            print(f"  prowlarr: indexer {definition} not in this Prowlarr version, skipped")
            continue
        existing = next((i for i in current if i.get("definitionName") == definition), None)
        body = _indexer_body(schema, managed, existing)
        if existing:
            old = _field_values(existing.get("fields"))
            changed = any(old.get(k) != v for k, v in managed.items())
            changed |= any(existing.get(k) != body[k] for k in ("name", "enable", "priority", "appProfileId"))
            if not changed:
                continue
            body["id"] = existing["id"]
            p.call(f"/indexer/{int(existing['id'])}", body, "PUT")
            print(f"  prowlarr: indexer {body['name']} updated")
        else:
            try:
                made = p.call("/indexer", body)
                current.append(made if isinstance(made, dict) and made.get("id") else body)
                print(f"  prowlarr: indexer {body['name']} added")
            except RuntimeError as e:
                print(f"  prowlarr: indexer {definition} not added ({e})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default=str(Path.home() / "services/integrations.env"))
    ap.add_argument("--creds", default=str(Path.home() / "services/credentials.txt"))
    a = ap.parse_args()
    envp, credp = Path(a.env), Path(a.creds)
    q = env_file(envp)
    if not q.get("QBIT_PASSWORD"):
        print("QBIT_USER / QBIT_PASSWORD missing in", envp)
        return 1
    creds = credp.read_text() if credp.exists() else ""
    m = re.search(r"(?m)^ARR_PASSWORD=(\S+)", creds)
    password = m.group(1) if m else secrets.token_urlsafe(12)
    if not m:                              # kept before the apps get it: a run that stops halfway must not leave an unknown login
        credp.touch(mode=0o600)
        os.chmod(credp, 0o600)
        with credp.open("a") as f:
            f.write("\n# Prowlarr :9696 / Radarr :7878 / Sonarr :8989 / Lidarr :8686 - user " + ARR_USER + "\n"
                    f"ARR_PASSWORD={password}\n")
    running = {}
    for name in APPS:
        if not (HERE / name / "config.xml").exists():
            continue
        api = Api(name)
        if api.up():
            running[name] = api
        else:
            print(f"{name}: not answering, skipped")
    qurl = q.get("QBIT_URL", "http://127.0.0.1:8085")
    if "sonarr" in running:
        qbit_category(qurl, q["QBIT_USER"], q["QBIT_PASSWORD"], "tv", "/downloads/tv")
    for name, api in running.items():
        print(name)
        set_login(api, ARR_USER, password)
        if name != "prowlarr":
            setup_app(api, q)
    if "prowlarr" in running:
        print("prowlarr")
        setup_prowlarr(running["prowlarr"], {k: v for k, v in running.items() if k != "prowlarr"})
    vals = {}
    for name in APPS:
        if (HERE / name / "config.xml").exists():
            api = running.get(name) or Api(name)
            vals[f"{name.upper()}_URL"] = f"http://127.0.0.1:{api.port}"
            vals[f"{name.upper()}_API_KEY"] = api.key
    append_env(envp, vals)

    print("done; API keys in", envp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
