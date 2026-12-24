#!/usr/bin/env python3
"""After arr-setup.py: LazyLibrarian (books + audiobooks) and each app's own qBittorrent category.

What it does (safe to run again; it only fills in what is missing):
  - LazyLibrarian: folders (/books, /books/Audiobooks, /downloads), API on + key, web login (ARR user/password),
    qBittorrent at 127.0.0.1:8085 with category "lazylibrarian"; key saved to integrations.env
  - qBittorrent categories radarr/sonarr/lidarr/lazylibrarian (same folders as movies/tv/music/books)
  - Radarr/Sonarr/Lidarr download clients use those categories (the agent's download sorter then leaves their
    downloads alone - the apps import them themselves; otherwise every film was filed twice)
  - Prowlarr pushes its indexers to LazyLibrarian

Run from ~/services/arr:  python3 arr-extras.py      (needs integrations.env + credentials.txt from the installer)
Apps behind the VPN answer on the LAN address, not 127.0.0.1, from the host - so the host side uses LAN_IP.
"""
from __future__ import annotations

import configparser
import getpass
import http.cookiejar
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path.home()
SV = HOME / "services"
INTEG = SV / "integrations.env"
CRED = SV / "credentials.txt"


def env() -> dict[str, str]:
    out = {}
    for line in INTEG.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def lan_ip() -> str:
    try:
        return subprocess.check_output(["hostname", "-I"], text=True).split()[0]
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


def wait(url: str, tries: int = 60) -> bool:
    for _ in range(tries):
        try:
            urllib.request.urlopen(url, timeout=5)
            return True
        except urllib.error.HTTPError:
            return True  # it answers (login page / 401)
        except Exception:  # noqa: BLE001
            time.sleep(5)
    return False


def api(base: str, key: str, path: str, data=None, method: str = "GET"):
    r = urllib.request.Request(base + path, method=method, data=json.dumps(data).encode() if data is not None else None,
                               headers={"X-Api-Key": key, "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=60).read() or b"null")


def main() -> int:
    e = env()
    ip = lan_ip()
    cred = CRED.read_text() if CRED.exists() else ""
    m = re.search(r"^ARR_PASSWORD=\s*(\S+)", cred, re.M)
    arr_pw = m.group(1) if m else ""
    arr_user = os.environ.get("ARR_USER") or getpass.getuser()      # the same default as arr-setup.py

    # --- LazyLibrarian config.ini (container stopped while editing so it can't overwrite the file)
    cfg = SV / "arr" / "lazylibrarian" / "config.ini"
    if not cfg.exists():
        subprocess.run(["docker", "compose", "up", "-d", "lazylibrarian"], cwd=SV / "arr", check=False)
        for _ in range(60):
            if cfg.exists():
                break
            time.sleep(3)
    key = e.get("LAZYLIBRARIAN_API_KEY", "")
    if cfg.exists():
        subprocess.run(["docker", "stop", "lazylibrarian"], check=False, capture_output=True)
        c = configparser.RawConfigParser()
        c.optionxform = str.lower
        c.read(cfg)
        if "GENERAL" not in c:
            c["GENERAL"] = {}
        g = c["GENERAL"]
        key = key or g.get("api_key") or secrets.token_hex(16)
        g.update({"ebook_dir": "/books", "audio_dir": "/books/Audiobooks", "download_dir": "/downloads",
                  "api_enabled": "True", "api_key": key, "http_port": "5299", "http_user": arr_user})
        if arr_pw:
            g["http_pass"] = arr_pw
        with open(cfg, "w") as fh:
            c.write(fh)
        subprocess.run(["docker", "start", "lazylibrarian"], check=False, capture_output=True)
        (HOME / "Books" / "Audiobooks").mkdir(parents=True, exist_ok=True)
        if "LAZYLIBRARIAN_API_KEY=" not in INTEG.read_text():
            with INTEG.open("a") as fh:
                fh.write(f"LAZYLIBRARIAN_URL=http://{ip}:5299\nLAZYLIBRARIAN_API_KEY={key}\n")
        ll = f"http://{ip}:5299/api?apikey={key}"
        if wait(f"http://{ip}:5299/"):
            for group, name, value in (("QBITTORRENT", "qbittorrent_host", "127.0.0.1"), ("QBITTORRENT", "qbittorrent_port", "8085"),
                                       ("QBITTORRENT", "qbittorrent_user", e.get("QBIT_USER", "admin")),
                                       ("QBITTORRENT", "qbittorrent_pass", e.get("QBIT_PASSWORD", "")),
                                       ("QBITTORRENT", "qbittorrent_label", "lazylibrarian"), ("TORRENT", "tor_downloader_qbittorrent", "1")):
                q = urllib.parse.urlencode({"cmd": "writeCFG", "group": group, "name": name, "value": value})
                try:
                    urllib.request.urlopen(f"{ll}&{q}", timeout=30)
                except Exception as err:  # noqa: BLE001
                    print("lazylibrarian:", name, err)
            print("LazyLibrarian configured")

    # --- qBittorrent: one category per app (same folders as the manual categories)
    qb = f"http://{ip}:8085"
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def qpost(path: str, data: dict) -> bytes:
        return op.open(urllib.request.Request(qb + path, data=urllib.parse.urlencode(data).encode(), headers={"Referer": qb}), timeout=20).read()
    try:
        qpost("/api/v2/auth/login", {"username": e.get("QBIT_USER", "admin"), "password": e.get("QBIT_PASSWORD", "")})
        cats = json.loads(op.open(qb + "/api/v2/torrents/categories", timeout=20).read())
        for name, path in (("radarr", "/downloads/movies"), ("sonarr", "/downloads/tv"), ("lidarr", "/downloads/music"),
                           ("lazylibrarian", "/downloads/books")):
            qpost("/api/v2/torrents/" + ("editCategory" if name in cats else "createCategory"), {"category": name, "savePath": path})
        print("qBittorrent categories ready")
    except Exception as err:  # noqa: BLE001
        print("qbittorrent categories:", err)

    # --- each arr app's download client -> its own category
    for app, port, ver, k, fld in (("radarr", 7878, "v3", "RADARR_API_KEY", "movieCategory"), ("sonarr", 8989, "v3", "SONARR_API_KEY", "tvCategory"),
                                   ("lidarr", 8686, "v1", "LIDARR_API_KEY", "musicCategory")):
        if not e.get(k):
            continue
        base = f"http://{ip}:{port}/api/{ver}"
        for _ in range(30):
            try:
                api(base, e[k], "/system/status")
                break
            except Exception:  # noqa: BLE001
                time.sleep(5)
        try:
            for dc in api(base, e[k], "/downloadclient"):
                for f in dc["fields"]:
                    if f["name"] == fld:
                        f["value"] = app
                api(base, e[k], f"/downloadclient/{dc['id']}?forceSave=true", dc, "PUT")
            print(app, "-> category", app)
        except Exception as err:  # noqa: BLE001
            print(app, "category not changed:", err)

    # --- Prowlarr -> LazyLibrarian
    pk = e.get("PROWLARR_API_KEY", "")
    if pk and key:
        base = f"http://{ip}:9696/api/v1"
        try:
            if not any(a["implementation"] == "LazyLibrarian" for a in api(base, pk, "/applications")):
                s = next(x for x in api(base, pk, "/applications/schema") if x["implementation"] == "LazyLibrarian")
                for f in s["fields"]:
                    f["value"] = {"prowlarrUrl": "http://127.0.0.1:9696", "baseUrl": "http://127.0.0.1:5299", "apiKey": key}.get(f["name"], f.get("value"))
                s["name"], s["syncLevel"] = "LazyLibrarian", "fullSync"
                api(base, pk, "/applications?forceSave=true", s, "POST")
                api(base, pk, "/command", {"name": "ApplicationIndexerSync"}, "POST")
            print("Prowlarr -> LazyLibrarian linked")
        except Exception as err:  # noqa: BLE001
            print("prowlarr link:", err)
    return 0


if __name__ == "__main__":
    sys.exit(main())
