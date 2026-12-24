#!/usr/bin/env python3
"""Send files (recordings, photos, documents) to your Homelab server through a receive link.

    python send_to_homelab.py <receive-link> <file-or-folder> [more ...] [--decrypt-key HEX] [--recursive]

Make the receive link in the web UI (Receive tab) or the phone app. Everything is virus-scanned by the
server; documents, pictures, audio and video arrive by themselves, anything else waits for your OK.
Files already sent are remembered in `.sent-to-homelab.json` next to this script's working folder, so
running it again only sends new ones. Standard library only (add `cryptography` only for --decrypt-key).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MEMORY = Path(".sent-to-homelab.json")


def upload(link: str, path: Path, name: str) -> tuple[int, str]:
    token = link.rstrip("/").rsplit("/s/", 1)[-1]
    base = link.rstrip("/").rsplit("/s/", 1)[0]
    with path.open("rb") as f:             # sent from the disk: recordings can be bigger than the memory
        req = urllib.request.Request(f"{base}/s/{token}/up/{urllib.parse.quote(name)}", data=f, method="PUT",
                                     headers={"Content-Length": str(path.stat().st_size), "Content-Type": "application/octet-stream"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return r.status, r.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")
        except OSError as e:
            return 0, f"not sent: {e}"


def digest_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while piece := f.read(1 << 20):
            h.update(piece)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("link")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--recursive", action="store_true")
    ap.add_argument("--decrypt-key", help="64 hex chars: decrypt rec-01 clips first (needs rec01_decrypt.py beside this)")
    a = ap.parse_args()
    sent = json.loads(MEMORY.read_text()) if MEMORY.exists() else {}
    files: list[Path] = []
    for p in map(Path, a.paths):
        files += [f for f in (p.rglob("*") if a.recursive else p.glob("*")) if f.is_file()] if p.is_dir() else [p]
    bad = 0
    for f in sorted(files):
        if f.name.startswith(".") or (a.decrypt_key and f.name.lower().endswith(".dec.wav")):    # .dec.wav: made below, sent as its original
            continue
        digest = digest_of(f)
        if sent.get(str(f)) == digest:
            continue
        send = f
        if a.decrypt_key and f.suffix.lower() == ".wav":
            import subprocess
            tool = Path(__file__).with_name("rec01_decrypt.py")
            subprocess.run([sys.executable, str(tool), "--key", a.decrypt_key, str(f)], check=True)
            dec = f.with_name(f.stem + ".dec" + f.suffix)
            send = dec if dec.exists() else f
        code, msg = upload(a.link, send, f.name)
        print(f"{f.name}: {code} {msg}")
        if code in (200, 202):
            sent[str(f)] = digest
            MEMORY.write_text(json.dumps(sent, indent=1))      # after each one: a stop halfway must not send them all again
        else:
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
