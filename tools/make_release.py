#!/usr/bin/env python3
"""Build the files for a GitHub Release.

    python tools/make_release.py 2.0.0 [--apks apks] [--out release]

Writes into --out (default: release/, which git ignores):
  homelab-<v>.zip            everything for the server PC: agent/ + desktop/ + pen/ + apks/ + guides.
                             Unzip it and run the installer in agent/ — it also puts the apps on the
                             server so phones/watches/desktops can update themselves.
  homelab-linux.zip, install-homelab-linux.sh   a new server on Ubuntu / Debian
  homelab-wsl.zip, install-homelab-wsl.sh       a new server inside WSL on Windows
  homelab-desktop-<v>.zip    just the desktop app, for other computers
  quickpanel-dArkOS.zip      the quick panel and Homelab Retro for handhelds; installed panels update themselves from it
  homelab-phone-<v>.apk, homelab-watch-<v>.apk, watch-finder-<v>.apk
  Homelab-Watch-Guide.pdf, Homelab-Pen-Guide.pdf
  SHA256SUMS                 checksums of all of the above

APKs are taken from --apks (homelab-phone.apk, homelab-watch.apk, watch-finder.apk), or from each
app's build output when --apks is "build".
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APKS = {"homelab-phone": "phone", "homelab-watch": "watch", "watch-finder": "finder"}
SKIP_DIRS = {"__pycache__", ".gradle", ".kotlin", "build", ".idea", "venv", ".venv", "apps", "files",
             "notes", "cloud", "thumbs", "qemu", "update-tmp"}
SKIP_FILES = {"config.toml", "local.properties"}
SKIP_SUFFIX = {".pyc", ".log", ".jks", ".keystore"}


def wanted(rel: Path) -> bool:
    if any(p.startswith("backup-") for p in rel.parts[:-1]):           # server-update backups
        return False
    if any(p in SKIP_DIRS or (p.startswith(".") and p not in (".github",)) for p in rel.parts[:-1]):
        return False
    name = rel.name
    if name in SKIP_FILES or rel.suffix in SKIP_SUFFIX or name.endswith("-token.txt"):
        return False
    if rel.suffix == ".json" and len(rel.parts) == 2 and rel.parts[0] in ("agent", "pen"):      # runtime state, never shipped
        return False
    if rel.parts[0] == "pen" and rel.suffix == ".exe":                   # fetched by fetch-tools.ps1
        return False
    return True


def add_tree(z: zipfile.ZipFile, src: Path, arc: str, sums: list[str] | None = None) -> int:
    n = 0
    for f in sorted(src.rglob("*")):
        rel = f.relative_to(ROOT)
        if f.is_file() and not f.is_symlink() and wanted(rel):
            info = zipfile.ZipInfo.from_file(f, f"{arc}/{f.relative_to(src).as_posix()}")
            if f.suffix in (".sh", ".command") or f.name == "gradlew":
                info.external_attr = (0o755 & 0xFFFF) << 16                 # keep scripts runnable
            info.compress_type = zipfile.ZIP_DEFLATED
            data = f.read_bytes()
            z.writestr(info, data)
            if sums is not None:
                sums.append(f"{hashlib.sha256(data).hexdigest()}  {info.filename.split('/', 1)[1]}")
            n += 1
    return n


def installer(out: Path, kind: str, apks: dict[str, Path], docs: list[str]) -> None:
    """homelab-<kind>.zip: everything a new server needs, with install-everything.sh; the .sh beside it fetches the zip."""
    r = ROOT / "tools/release"
    with zipfile.ZipFile(out / f"homelab-{kind}.zip", "w", zipfile.ZIP_DEFLATED) as z:
        def put(src: Path, name: str, run: bool = False) -> None:
            info = zipfile.ZipInfo.from_file(src, f"homelab/{name}")
            info.external_attr = ((0o755 if run else 0o644) & 0xFFFF) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, src.read_bytes())
        for d, to in (("agent", "agent"), ("desktop", "desktop"), ("pen", "pen"), ("retro/pushed", "retro/pushed"),
                      ("tools/services", "services"), ("tools/claude-bg", "claude-bg")):
            add_tree(z, ROOT / d, f"homelab/{to}")
        for name, src in apks.items():
            put(src, f"apks/{name}.apk")
        for p in (*docs, "docs/TAILSCALE.md", "docs/PHOTO-DESTINATION.md", "docs/AUDIO-RECORDER.md", "docs/OWNER-TODO-GUIDE.md"):
            put(ROOT / p, p)
        for p in ("tools/send-to-phone", "tools/assistant/homelab-find"):          # agent/install.sh takes them from here
            put(ROOT / p, p, True)
        put(ROOT / "tools/README-PUBLIC.md", "INSTALL.md")
        put(ROOT / "tools/install-everything.sh", "install-everything.sh", True)
        put(ROOT / "tools/install.conf.example", "install.conf.example")
        if kind == "wsl":
            put(r / "install-homelab-linux.sh", "linux.sh", True)
            put(r / "install-homelab-wsl.sh", "install-homelab-wsl.sh", True)
            put(r / "Install Homelab.cmd", "Install Homelab.cmd")
            for p in ("install-homelab.ps1", "windows-side.ps1"):
                put(r / p, f"windows/{p}")
    shutil.copy2(r / f"install-homelab-{kind}.sh", out)
    print(f"homelab-{kind}.zip")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("version")
    ap.add_argument("--apks", default="apks")
    ap.add_argument("--panel", default="", help="the quick panel's folder made by retro/quickpanel/pack.sh")
    ap.add_argument("--out", default="release")
    a = ap.parse_args()
    v = a.version.lstrip("v")
    out = (ROOT / a.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    apks: dict[str, Path] = {}
    for name, app in APKS.items():
        src = (ROOT / app / "app/build/outputs/apk/release/app-release.apk") if a.apks == "build" else (ROOT / a.apks / f"{name}.apk")
        if not src.exists():
            sys.exit(f"missing {src} — build the apps first (see CONTRIBUTING.md)")
        apks[name] = src
        shutil.copy2(src, out / f"{name}-{v}.apk")

    docs = [p for p in ("README.md", "LICENSE", "CHANGELOG.md", "CREDITS.md", "SECURITY.md",
                        "Homelab-Watch-Guide.pdf", "Homelab-Pen-Guide.pdf") if (ROOT / p).exists()]
    with zipfile.ZipFile(out / f"homelab-{v}.zip", "w") as z:
        top = f"homelab-{v}"
        sums: list[str] = []  # SHA256SUMS inside the zip: the server checks it before a phone-sent update
        n = sum(add_tree(z, ROOT / d, f"{top}/{d}", sums) for d in ("agent", "desktop", "pen", "retro/pushed"))
        for name, src in apks.items():
            z.write(src, f"{top}/apks/{name}.apk", zipfile.ZIP_STORED)
            sums.append(f"{hashlib.sha256(src.read_bytes()).hexdigest()}  apks/{name}.apk")
        for p in docs:
            z.write(ROOT / p, f"{top}/{p}", zipfile.ZIP_DEFLATED)
            sums.append(f"{hashlib.sha256((ROOT / p).read_bytes()).hexdigest()}  {p}")
        z.writestr(f"{top}/SHA256SUMS", "\n".join(sums) + "\n")
    print(f"homelab-{v}.zip: {n} source files + {len(apks)} APKs + {len(docs)} docs")
    with zipfile.ZipFile(out / f"homelab-desktop-{v}.zip", "w") as z:
        n = add_tree(z, ROOT / "desktop", "homelab-desktop")
        z.write(ROOT / "LICENSE", "homelab-desktop/LICENSE", zipfile.ZIP_DEFLATED)
    print(f"homelab-desktop-{v}.zip: {n} files")
    installer(out, "linux", apks, docs)
    installer(out, "wsl", apks, docs)
    if a.panel:
        panel = Path(a.panel).resolve()
        if not (panel / "SHA256SUMS").exists():
            sys.exit(f"{panel} is not a folder made by retro/quickpanel/pack.sh")
        with zipfile.ZipFile(out / "quickpanel-dArkOS.zip", "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(p for p in panel.rglob("*") if p.is_file()):
                z.write(f, f"quickpanel/{f.relative_to(panel).as_posix()}")
            z.write(ROOT / "retro/quickpanel/Install Quick Panel.sh", "Install Quick Panel.sh")
        print("quickpanel-dArkOS.zip")
    for p in ("Homelab-Watch-Guide.pdf", "Homelab-Pen-Guide.pdf"):
        if (ROOT / p).exists():
            shutil.copy2(ROOT / p, out / p)

    lines = []
    for f in sorted(out.iterdir()):
        if f.is_file():
            lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}")
    (out / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    print(f"wrote {len(lines)} files + SHA256SUMS to {out}")


if __name__ == "__main__":
    main()
