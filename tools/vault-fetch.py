#!/usr/bin/env python3
"""Offline Vault downloader (2026-11-15). Fills ~/Vault/<category>/ from the owner's approved list, resumably,
at low priority. Run by the user service `homelab-vault` (nice 19, idle I/O); safe to re-run any time:
finished files are skipped (aria2 .aria2 control files resume half-done ones).

  vault-fetch.py            fetch everything not there yet
  vault-fetch.py --list     show the plan (name, size when known, state)
  vault-fetch.py --check    write ~/Vault/SHA256SUMS for every finished file (and verify against an old one)

Kiwix ZIMs are looked up in the Kiwix catalogue so the newest version is taken; an older version of the same ZIM
is deleted after the new one finished (never two copies). Torrent-only items go to qBittorrent instead.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

VAULT = Path.home() / "Vault"
UA = {"User-Agent": "homelab-vault/1.0"}
STATE = VAULT / ".vault-state.json"

# (category, kiwix name, flavour preference)  - flavour "" = the only/first one
KIWIX = [
    ("kiwix", "wiktionary_en_all", "maxi nopic"), ("kiwix", "wikibooks_en_all", "maxi"), ("kiwix", "wikisource_en_all", "maxi"),
    ("kiwix", "wikivoyage_en_all", "maxi"), ("kiwix", "ifixit_en_all", ""), ("kiwix", "mdwiki_en_all", "maxi"),  # WikiMed
    ("kiwix", "appropedia_en_all", "maxi"), ("kiwix", "energypedia_en_all", "maxi"),
    # 2026-11-24 owner: Khan Academy (172 GB) removed to free the 2 TB drive - not fetched any more
    ("kiwix", "phet_en_all", ""), ("kiwix", "lrnselfreliance_en_all", ""), ("kiwix", "canadian-prepper_en_preppingfood", ""),
    ("kiwix", "canadian-prepper_en_winterprepping", ""),
    *[("kiwix", f"libretexts.org_en_{s}", "") for s in ("bio", "chem", "eng", "geo", "human", "math", "med", "phys", "stats", "workforce", "k12")],
    *[("kiwix", f"{s}.stackexchange.com_en_all", "") for s in
      ("electronics", "diy", "gardening", "cooking", "ham", "physics", "unix", "raspberrypi",
       "arduino", "engineering", "chemistry", "biology", "outdoors", "sustainability", "mechanics", "woodworking", "homebrew")],
    ("kiwix", "superuser.com_en_all", ""), ("kiwix", "askubuntu.com_en_all", ""),
    *[("docs", f"devdocs_en_{s}", "") for s in ("python", "c", "cpp", "kotlin", "javascript", "bash", "git", "docker", "rust", "go",
                                                  "html", "css", "dom", "nginx", "postgresql", "sqlite", "cmake", "numpy", "pandas", "latex")],
]

# (category, file name, url) - plain HTTP(S); aria2 resumes. Sizes are approximate.
DIRECT = [
    # 2026-11-23 owner: offline maps removed (they filled the 2 TB drive) - not fetched any more
    # astronomy
    ("astronomy", "de440.bsp", "https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de440.bsp"),
    ("astronomy", "de441_part-1.bsp", "https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de441_part-1.bsp"),
    ("astronomy", "de441_part-2.bsp", "https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de441_part-2.bsp"),
    *[("astronomy/stellarium", f, f"https://github.com/Stellarium/stellarium-data/releases/download/stars-3.0/{f}")
      for f in ("stars_4_1v0_6.cat", "stars_5_1v0_6.cat", "stars_6_1v0_4.cat", "stars_7_1v0_4.cat", "stars_8_2v0_3.cat")],
    ("astronomy/gaiasky", "@gaiasky", ""),
    # operating systems / rescue
    ("isos", "ubuntu-26.04.1-desktop-amd64.iso", "https://releases.ubuntu.com/26.04/ubuntu-26.04.1-desktop-amd64.iso"),
    ("isos", "@systemrescue", ""), ("isos", "@tails", ""), ("isos", "@debian-dvd1", ""),
    # software vault (installers for Windows + Linux)
    ("software", "@kiwix-desktop", ""), ("software", "@calibre", ""), ("software", "@vlc", ""), ("software", "@qgis", ""),
    ("software", "@stellarium", ""),
    # security / references
    ("docs", "rfc-all.tar.gz", "https://www.rfc-editor.org/in-notes/tar/RFC-all.tar.gz"),
    ("docs", "esp-idf-en.pdf", "https://docs.espressif.com/projects/esp-idf/en/latest/esp32s3/esp-idf-en-master-esp32s3.pdf"),
    ("manuals/datasheets", "esp32-s3_datasheet_en.pdf", "https://www.espressif.com/sites/default/files/documentation/esp32-s3_datasheet_en.pdf"),
    ("manuals/datasheets", "esp32-c5_datasheet_en.pdf", "https://www.espressif.com/sites/default/files/documentation/esp32-c5_datasheet_en.pdf"),
    ("manuals/datasheets", "nRF52840_PS_v1.11.pdf", "https://docs-be.nordicsemi.com/bundle/ps_nrf52840/attach/nRF52840_PS_v1.11.pdf"),
    ("survival/seeds", "usda-plants-complete-list.txt", "https://plants.usda.gov/assets/docs/CompletePLANTSList/plantlst.txt"),
    ("radio", "winlink-express-installer.zip", "https://downloads.winlink.org/User%20Programs/Winlink_Express_install.zip"),
    ("manuals/radio", "ANACOM-QNAF.pdf", "https://www.anacom.pt/streaming/QNAF2024.pdf?contentId=1772389&field=ATTACHED_FILE"),
]

# archive.org items, fetched over BitTorrent by aria2 (category, identifier)
ARCHIVE = [
    ("survival", "survivor_library_catalog_index_20260425-043216"),   # Survivor Library technical publications (~150 GB)
    ("manuals/military", "2023-2024-us-army-fm"),                      # US Army field manuals, current public ones
    ("manuals/military", "index_united_states_army_field_manuals"),
    ("books/openstax", "openstax_mirror_library"),
    ("books/openstax", "cnx-org-col12105"),                            # University Physics, all volumes
    ("nasa", "apollo-docs"),                                           # NASA Apollo documentation (curated NASA set)
]

# archive.org subject searches (owner's picks 4,6,7,8,9,13 - 2026-11-15): (category, query, how many items, max GB each)
ARCHIVE_SEARCH = [
    ("survival/water", 'CAWST AND (water OR filter OR well)', 8, 2),                       # 4 water treatment manuals
    ("survival/water", 'title:("drinking water" AND (treatment OR guidelines)) AND mediatype:texts', 6, 1),
    ("survival/seeds", 'title:("seed saving" OR "saving seeds" OR "seed saver" OR "seed to seed") AND mediatype:texts', 10, 1),  # 6 seed saving
    ("survival/build", '(title:("open source ecology" OR osewiki OR "global village construction") OR identifier:osewiki*) AND mediatype:(texts OR data OR zim OR software)', 6, 3),  # 7 OSE GVCS
    ("survival/build", '(title:("practical action" OR "technical brief" OR "intermediate technology") OR identifier:PracticalAction*) AND mediatype:texts', 15, 2),     # 8 Practical Action
    ("survival/trades", 'title:("shop theory") AND mediatype:texts', 3, 1),                # 9 public-domain trade books
    ("survival/trades", 'title:("chemical formulary") AND mediatype:texts', 5, 1),
    ("survival/trades", 'title:(blacksmithing OR "the art of blacksmithing" OR forging) AND mediatype:texts AND date:[1800-01-01 TO 1928-12-31]', 10, 1),
    ("survival/trades", 'title:("machine shop" OR machinery OR "lathe work") AND mediatype:texts AND date:[1880-01-01 TO 1928-12-31]', 10, 1),
    ("radio", 'title:(NVIS OR "near vertical incidence") AND mediatype:texts', 5, 1),     # 13 radio
    ("radio", 'title:(antenna AND (handbook OR book)) AND mediatype:texts AND date:[1900-01-01 TO 1965-12-31]', 5, 1),
]

# GitHub releases: (category, repo, asset name regex) - newest release, every matching asset
GH_RELEASES = [
    ("radio/meshtastic-firmware", "meshtastic/firmware", r"^firmware-.*\.zip$"),   # every board (13)
    ("radio/winlink-pat", "la5nta/pat", r"(linux_amd64|linux_arm64|windows_amd64|\.deb$)"),
    ("radio/js8call", "js8call/js8call", r"\.(exe|deb|AppImage|tgz|zip)$"),
]

# git mirrors (category, folder, repo, depth)
GIT = [
    ("security", "SecLists", "https://github.com/danielmiessler/SecLists.git", 1),
    ("security", "cvelistV5", "https://github.com/CVEProject/cvelistV5.git", 1),
    ("docs", "meshtastic-firmware", "https://github.com/meshtastic/firmware.git", 1),
    ("docs", "meshtastic-docs", "https://github.com/meshtastic/meshtastic.git", 1),
    ("docs", "kicad-symbols", "https://gitlab.com/kicad/libraries/kicad-symbols.git", 1),
    ("docs", "kicad-footprints", "https://gitlab.com/kicad/libraries/kicad-footprints.git", 1),
    ("docs", "arduino-docs", "https://github.com/arduino/docs-content.git", 1),
]

# Ollama models (pulled into ~/.ollama, then exported as GGUF copies into ~/Vault/ai-models/<name>)
OLLAMA = ["qwen3:32b", "qwen3:14b", "qwen3:8b", "qwen3:4b", "gemma3:27b", "gemma3:12b", "gemma3:4b", "qwen2.5vl:7b",
          "llava:7b", "deepseek-r1:14b", "phi4-mini", "llama3.2:3b", "qwen2.5-coder:14b", "nomic-embed-text", "bge-m3"]
# whisper (speech to text) ggml models for offline transcription
WHISPER = [("ai-models/whisper", f"ggml-{m}.bin", f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{m}.bin")
           for m in ("large-v3-turbo", "medium", "small", "base")]

OLLAMA_BIN = str(Path.home() / ".local/ollama/bin/ollama")
GUTENBERG_RSYNC = "aleph.gutenberg.org::gutenberg"


def get(url: str, timeout: int = 30) -> str:
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read().decode("utf-8", "replace")


def kiwix_url(name: str, pref: str) -> tuple[str, int] | None:
    t = get(f"https://library.kiwix.org/catalog/v2/entries?name={name}&count=30")
    links = re.findall(r'href="(https://[^"]+?\.zim)\.meta4"', t)
    sizes = [int(x) for x in re.findall(r'length="(\d+)"', t)]
    pairs = list(zip(links, sizes)) if len(sizes) == len(links) else [(u, 0) for u in links]
    if not pairs:
        return None
    for fl in (pref.split() or [""]):
        for u, s in pairs:
            if not fl or f"_{fl}_" in u.rsplit("/", 1)[-1]:
                return u, s
    return pairs[0]


def resolve(special: str) -> tuple[str, str] | None:
    """Dynamic names -> (file name, url)."""
    try:

        if special == "@systemrescue":
            v = re.findall(r"systemrescue-([\d.]+)-amd64\.iso", get("https://www.system-rescue.org/Download/"))[0]
            return f"systemrescue-{v}-amd64.iso", f"https://fastly-cdn.system-rescue.org/releases/{v}/systemrescue-{v}-amd64.iso"
        if special == "@tails":
            j = json.loads(get("https://tails.net/install/v2/Tails/amd64/stable/latest.json"))
            u = [i["url"] for i in j["installations"][0]["installation-paths"] if i["type"] == "img"][0]
            return u.rsplit("/", 1)[-1], u
        if special == "@debian-dvd1":
            base = "https://cdimage.debian.org/debian-cd/current/amd64/iso-dvd/"
            n = re.findall(r'href="(debian-[\d.]+-amd64-DVD-1\.iso)"', get(base))[0]
            return n, base + n
        if special == "@gaiasky":
            # Gaia Sky's own data catalogue: the medium Gaia DR3 star set (the owner's pick: "download it")
            j = json.loads(get("https://gaia.ari.uni-heidelberg.de/gaiasky/repository/catalog/gaiasky-data.json"))
            for f in j.get("files", []):
                k = (f.get("key") or "") + " " + (f.get("name") or "")
                if "dr3" in k.lower() and ("medium" in k.lower() or "-med" in k.lower()) and "star" in k.lower():
                    u = f["file"]
                    return u.rsplit("/", 1)[-1], u
            return None
        if special == "@kiwix-desktop":
            return "kiwix-desktop_windows_x64.zip", "https://download.kiwix.org/release/kiwix-desktop/kiwix-desktop_windows_x64.zip"
        if special == "@calibre":
            return "calibre-64bit.msi", "https://calibre-ebook.com/dist/win64"
        if special == "@vlc":
            v = sorted(re.findall(r'href="(3\.\d+\.\d+)/"', get("https://download.videolan.org/pub/videolan/vlc/")),
                       key=lambda s: [int(x) for x in s.split(".")])[-1]
            return f"vlc-{v}-win64.exe", f"https://download.videolan.org/pub/videolan/vlc/{v}/win64/vlc-{v}-win64.exe"
        if special == "@qgis":
            return "QGIS-OSGeo4W-LTR.msi", "https://qgis.org/downloads/QGIS-OSGeo4W-LTR.msi"
        if special == "@stellarium":
            j = json.loads(get("https://api.github.com/repos/Stellarium/stellarium/releases/latest"))
            a = [x for x in j["assets"] if x["name"].endswith("win64.exe") or x["name"].endswith("-x86_64.AppImage")]
            return (a[0]["name"], a[0]["browser_download_url"]) if a else None
    except Exception as e:  # noqa: BLE001
        print(f"  {special}: can't resolve ({e})", flush=True)
    return None


def plan() -> list[dict]:
    out = []
    for cat, name, pref in KIWIX:
        try:
            got = kiwix_url(name, pref)
        except Exception as e:  # noqa: BLE001
            print(f"  {name}: catalogue error {e}", flush=True)
            got = None
        if got:
            u, s = got
            out.append({"cat": cat, "file": u.rsplit("/", 1)[-1], "url": u + ".meta4", "size": s, "kiwix": name})
        else:
            print(f"  {name}: not in the Kiwix catalogue", flush=True)
    for cat, fname, url in DIRECT + WHISPER:
        if fname.startswith("@"):
            r = resolve(fname)
            if not r:
                continue
            fname, url = r
        out.append({"cat": cat, "file": fname, "url": url, "size": 0})
    return out


KEEP_FREE = 100 << 30   # 2026-11-23: never fill the drive - stop while 100 GB are still free


def free_bytes() -> int:
    return shutil.disk_usage(str(VAULT)).free


def low_space(need: int = 0) -> bool:
    if free_bytes() - need < KEEP_FREE:
        print(f"stopping: less than {KEEP_FREE >> 30} GB would be left free", flush=True)
        return True
    return False


def finished(f: Path) -> bool:
    """aria2 makes the file at its full size at once and keeps `<name>.aria2` beside it until all of it is there."""
    return f.exists() and not f.with_name(f.name + ".aria2").exists()


def aria(items: list[dict]) -> None:
    todo = [i for i in items if not finished(VAULT / i["cat"] / i["file"])]
    room = free_bytes() - KEEP_FREE
    fits = []
    for i in todo:   # only what fits (sizes from the catalogues; unknown sizes count as 2 GB)
        size = int(i.get("size") or 0) or (2 << 30)
        if size <= room:
            fits.append(i)
            room -= size
        else:
            print(f"skipping {i['file']}: not enough room to keep {KEEP_FREE >> 30} GB free", flush=True)
    todo = fits
    if not todo:
        return
    inp = VAULT / ".aria2-input.txt"
    with inp.open("w") as f:
        for i in todo:
            f.write(f"{i['url']}\n  dir={VAULT / i['cat']}\n  out={i['file']}\n")
            if i["url"].endswith(".meta4"):
                f.write("  follow-metalink=mem\n")
    for i in todo:
        (VAULT / i["cat"]).mkdir(parents=True, exist_ok=True)
    print(f"downloading {len(todo)} file(s)", flush=True)
    subprocess.run(["aria2c", "-i", str(inp), "-c", "-j", "2", "-x", "4", "-s", "4", "--auto-file-renaming=false",
                    "--allow-overwrite=false", "--max-tries=20", "--retry-wait=30", "--summary-interval=300",
                    "--file-allocation=falloc", "--console-log-level=warn", "--check-integrity=true"], check=False)
    # a newer ZIM finished: remove older versions of the SAME ZIM and flavour (never two copies)
    for i in items:
        f = VAULT / i["cat"] / i["file"]
        if i.get("kiwix") and finished(f):
            stem = i["file"].rsplit("_", 1)[0]              # e.g. wikibooks_en_all_maxi
            for old in (VAULT / i["cat"]).glob(stem + "_*.zim"):
                if old.name != i["file"] and old.name.rsplit("_", 1)[0] == stem:
                    print(f"  replaced {old.name} by {i['file']}", flush=True)
                    old.unlink()


def archive_search() -> list[tuple[str, str]]:
    """Resolve ARCHIVE_SEARCH into (category, identifier): most-downloaded items first, size-capped."""
    out = []
    for cat, q, n, max_gb in ARCHIVE_SEARCH:
        url = ("https://archive.org/advancedsearch.php?q=" + urllib.parse.quote(q) +
               "&fl[]=identifier&fl[]=item_size&sort[]=downloads+desc&rows=" + str(n * 3) + "&output=json")
        try:
            docs = json.loads(get(url, 60))["response"]["docs"]
        except Exception as e:  # noqa: BLE001
            print(f"  archive search failed ({q}): {e}", flush=True)
            continue
        picked = [d["identifier"] for d in docs if 0 < int(d.get("item_size") or 0) <= max_gb * 1e9][:n]
        out += [(cat, i) for i in picked]
    return out


def gh_releases() -> None:
    for cat, repo, pat in GH_RELEASES:
        try:
            j = json.loads(get(f"https://api.github.com/repos/{repo}/releases/latest", 60))
        except Exception as e:  # noqa: BLE001
            print(f"  {repo}: no release info ({e})", flush=True)
            continue
        d = VAULT / cat / j.get("tag_name", "latest")
        d.mkdir(parents=True, exist_ok=True)
        for a in j.get("assets", []):
            if re.search(pat, a["name"]) and not finished(d / a["name"]):
                if low_space(int(a.get("size") or 0)):
                    return
                print(f"  {repo}: {a['name']}", flush=True)
                subprocess.run(["aria2c", "-c", "-x", "4", "--console-log-level=warn", "-d", str(d), "-o", a["name"],
                                a["browser_download_url"]], check=False)


def archive_torrents() -> None:
    for cat, ident in ARCHIVE + archive_search():
        d = VAULT / cat / ident
        if (d / ".done").exists():
            continue
        if low_space():
            return
        d.mkdir(parents=True, exist_ok=True)
        print(f"archive.org: {ident}", flush=True)
        r = subprocess.run(["aria2c", "-c", "--seed-time=0", "--bt-stop-timeout=1800", "--follow-torrent=mem", "--max-tries=10",
                            "--summary-interval=600", "--console-log-level=warn", "-d", str(d),
                            f"https://archive.org/download/{ident}/{ident}_archive.torrent"], check=False)
        if r.returncode == 0:
            (d / ".done").write_text(time.strftime("%F"))


def git_mirrors() -> None:
    for cat, folder, repo, depth in GIT:
        d = VAULT / cat / folder
        if (d / ".git").is_dir():
            subprocess.run(["git", "-C", str(d), "pull", "--ff-only", "-q"], check=False)
        else:
            d.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "clone", "-q", f"--depth={depth}", repo, str(d)], check=False)


def gutenberg() -> None:
    d = VAULT / "books" / "gutenberg-text"
    d.mkdir(parents=True, exist_ok=True)
    # every book's plain text (UTF-8 .txt), nothing else: the whole collection as text only
    subprocess.run(["rsync", "-a", "--partial", "--timeout=600", "--delete-after", "--prune-empty-dirs", "--include=*/",
                    "--include=*-0.txt", "--include=*.txt", "--exclude=*", GUTENBERG_RSYNC + "/", str(d) + "/"], check=False)


def ollama_models() -> None:
    have = subprocess.run([OLLAMA_BIN, "list"], capture_output=True, text=True).stdout
    for m in OLLAMA:
        if m.split(":")[0] in have and (":" not in m or m in have):
            continue
        print(f"ollama pull {m}", flush=True)
        subprocess.run([OLLAMA_BIN, "pull", m], check=False)
    note = VAULT / "ai-models" / "README.txt"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("Offline AI models live in ~/.ollama (Ollama). List: " + ", ".join(OLLAMA) +
                    "\nRun one: ollama run qwen3:8b   - the 27B/32B ones are for the gaming PC (RTX 5070); the server runs <=8B.\n"
                    "Whisper speech-to-text models: ./whisper/\n")


def checksums(full: bool = False) -> None:
    """SHA256SUMS for the Vault. Normal passes hash only new/changed files (size+mtime cache); `--check` re-hashes
    everything and reports files whose content changed without a new mtime (bit rot)."""
    out, cache_p = VAULT / "SHA256SUMS", VAULT / ".sums-cache.json"
    try:
        cache = json.loads(cache_p.read_text())
    except Exception:  # noqa: BLE001
        cache = {}
    lines, fresh = [], {}
    for p in sorted(VAULT.rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.name == "SHA256SUMS" or ".git" in p.parts or p.name.endswith(".aria2"):
            continue
        rel = p.relative_to(VAULT).as_posix()
        st = p.stat()
        key = f"{st.st_size}:{int(st.st_mtime)}"
        old = cache.get(rel)
        if old and old[0] == key and not full:
            d = old[1]
        else:
            h = hashlib.sha256()
            with p.open("rb") as f:
                for blk in iter(lambda: f.read(1 << 22), b""):
                    h.update(blk)
            d = h.hexdigest()
            if old and old[0] == key and old[1] != d:
                print(f"  BIT ROT? content changed but size/time did not: {rel}", flush=True)
        fresh[rel] = [key, d]
        lines.append(f"{d}  {rel}")
    out.write_text("\n".join(lines) + "\n")
    cache_p.write_text(json.dumps(fresh))


def main() -> int:
    VAULT.mkdir(exist_ok=True)
    if "--check" in sys.argv:
        checksums(full=True)
        return 0
    items = plan()
    if "--list" in sys.argv:
        for i in items:
            state = "done" if finished(VAULT / i["cat"] / i["file"]) else "todo"
            print(f"{state:5} {i['cat']:22} {i['file']:60} {i['size'] / 1e9:7.1f} GB")
        return 0
    t = time.time()
    aria(items)
    archive_torrents()
    gh_releases()
    git_mirrors()
    gutenberg()
    ollama_models()
    checksums()
    print(f"vault pass done in {int(time.time() - t)} s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
