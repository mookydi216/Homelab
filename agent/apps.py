"""App updates over the connection (Pillar 8).

The newest phone / watch / Watch Finder APKs live in an `apps/` folder beside config.toml (the
installers copy them there; `agent.py publish <apk>` adds one by hand). Each APK's package name and
version are read straight from its binary AndroidManifest.xml, so there is nothing to keep in step by
hand. Clients ask `/v1/app/latest?app=…`, compare the version code with their own and download the APK
in chunks (`/v1/app/download?app=…&offset=…`) — the encrypted channel carries at most a few MB per call.

Stdlib only (zipfile + struct).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import zipfile
from pathlib import Path
from typing import Any

# Which package is which app (what the clients ask for).
PACKAGES = {"dev.homelab.phone": "phone", "dev.homelab": "watch", "dev.homelab.finder": "finder",
            "dev.homelab.books": "books", "dev.homelab.claude": "claude", "dev.homelab.notes": "notes", "dev.homelab.gallery": "gallery", "dev.homelab.localai": "localai", "dev.homelab.music": "music", "dev.homelab.video": "video", "dev.clawatch": "clawatch",
            "dev.tacticalface": "tacticalface", "dev.t1000e.companion": "t1000",
            # TestMode side-by-side build (2026-11-21): its own package so it can be published to the
            # server as a separate app without ever overwriting the owner's normal phone app update.
            "dev.homelab.phone.testmode": "phone_testmode"}
CHUNK_MAX = 1024 * 1024

_ATTR_VERSION_CODE = 0x0101021B
_ATTR_VERSION_NAME = 0x0101021C


class ApkError(ValueError):
    pass


def _strings(buf: bytes, off: int) -> list[str]:
    """Decode an AXML string pool chunk starting at `off`."""
    _, header_size, _size = struct.unpack_from("<HHI", buf, off)
    count, _styles, flags, start, _ = struct.unpack_from("<IIIII", buf, off + 8)
    utf8 = bool(flags & 0x100)
    offsets = struct.unpack_from(f"<{count}I", buf, off + header_size)
    base = off + start
    out = []
    for o in offsets:
        p = base + o
        if utf8:
            n = buf[p]; p += 2 if n & 0x80 else 1          # utf-16 length (skipped)
            n = buf[p]
            if n & 0x80:
                n = ((n & 0x7F) << 8) | buf[p + 1]; p += 2
            else:
                p += 1
            out.append(buf[p:p + n].decode("utf-8", "replace"))
        else:
            n = struct.unpack_from("<H", buf, p)[0]; p += 2
            if n & 0x8000:
                n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", buf, p)[0]; p += 2
            out.append(buf[p:p + n * 2].decode("utf-16-le", "replace"))
    return out


def manifest_info(apk: str | Path) -> dict[str, Any]:
    """{package, version_code, version_name} from an APK's compiled AndroidManifest.xml."""
    try:
        with zipfile.ZipFile(apk) as z:
            buf = z.read("AndroidManifest.xml")
    except (OSError, KeyError, zipfile.BadZipFile) as e:
        raise ApkError(f"not an Android app package: {e}") from None
    if struct.unpack_from("<H", buf, 0)[0] != 0x0003:
        raise ApkError("unexpected manifest format")
    strings: list[str] = []
    res_ids: list[int] = []
    off = struct.unpack_from("<H", buf, 2)[0]
    while off + 8 <= len(buf):
        ctype, hsize, csize = struct.unpack_from("<HHI", buf, off)
        if csize < 8:
            break
        if ctype == 0x0001:
            strings = _strings(buf, off)
        elif ctype == 0x0180:
            res_ids = list(struct.unpack_from(f"<{(csize - hsize) // 4}I", buf, off + hsize))
        elif ctype == 0x0102:  # start element
            name_idx = struct.unpack_from("<I", buf, off + 20)[0]
            if strings and strings[name_idx] == "manifest":
                attr_start, attr_size, attr_count = struct.unpack_from("<HHH", buf, off + 24)
                info: dict[str, Any] = {}
                for i in range(attr_count):
                    a = off + 16 + attr_start + i * attr_size
                    _ns, name, raw, _vsize, _r, vtype, data = struct.unpack_from("<IIIHBBI", buf, a)
                    rid = res_ids[name] if name < len(res_ids) else 0
                    key = strings[name] if name < len(strings) else ""
                    value = strings[raw] if raw != 0xFFFFFFFF and raw < len(strings) else data
                    if rid == _ATTR_VERSION_CODE or key == "versionCode":
                        info["version_code"] = int(data if vtype in (0x10, 0x11) else value)
                    elif rid == _ATTR_VERSION_NAME or key == "versionName":
                        info["version_name"] = str(value)
                    elif key == "package":
                        info["package"] = str(value)
                if "package" not in info:
                    raise ApkError("the manifest names no package")
                info.setdefault("version_code", 0)
                info.setdefault("version_name", "")
                return info
        off += csize
    raise ApkError("no <manifest> element found")


def _signing_block(z: bytes) -> bytes | None:
    """The APK Signing Block (v2/v3 signatures), found just before the ZIP central directory."""
    eocd = z.rfind(b"PK\x05\x06")
    if eocd < 0 or eocd + 20 > len(z):
        return None
    cd_off = struct.unpack_from("<I", z, eocd + 16)[0]
    if cd_off < 24 or z[cd_off - 16:cd_off] != b"APK Sig Block 42":
        return None
    size = struct.unpack_from("<Q", z, cd_off - 24)[0]
    start = cd_off - size - 8
    if start < 0:
        return None
    return z[start + 8:cd_off - 24]  # the id-value pairs


def _lp(buf: bytes, off: int) -> tuple[bytes, int]:
    """One uint32-length-prefixed field: (data, next offset)."""
    n = struct.unpack_from("<I", buf, off)[0]
    return buf[off + 4:off + 4 + n], off + 4 + n


def signer_digest(apk: str | Path) -> str | None:
    """SHA-256 of the certificate the APK is signed with (APK Signature Scheme v3/v2, else the v1 JAR
    signature). Android only installs an update signed with the same certificate, so a published
    update must match the one devices already have. None if it can't be read."""
    data = Path(apk).read_bytes()
    block = _signing_block(data)
    if block:
        pairs: dict[int, bytes] = {}
        off = 0
        while off + 12 <= len(block):
            n = struct.unpack_from("<Q", block, off)[0]
            pid = struct.unpack_from("<I", block, off + 8)[0]
            pairs[pid] = block[off + 12:off + 8 + n]
            off += 8 + n
        for pid in (0xF05368C0, 0x7109871A):  # v3, v2
            if pid not in pairs:
                continue
            try:
                signers, _ = _lp(pairs[pid], 0)
                signer, _ = _lp(signers, 0)
                signed_data, _ = _lp(signer, 0)
                _digests, o = _lp(signed_data, 0)
                certs, _ = _lp(signed_data, o)
                cert, _ = _lp(certs, 0)
                return hashlib.sha256(cert).hexdigest()
            except struct.error:
                continue
    try:  # v1: the PKCS#7 file in META-INF/
        from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
        with zipfile.ZipFile(apk) as z:
            name = next(n for n in z.namelist() if n.startswith("META-INF/") and n.upper().endswith((".RSA", ".EC", ".DSA")))
            certs = pkcs7.load_der_pkcs7_certificates(z.read(name))
        return hashlib.sha256(certs[0].public_bytes(Encoding.DER)).hexdigest() if certs else None
    except Exception:  # noqa: BLE001 - unsigned / unreadable
        return None


MAX_UPLOAD = 300 * 1024 * 1024


class Apps:
    def __init__(self, folder: str | Path, legacy_apk: str = "", legacy_version: str = "") -> None:
        self.folder = Path(folder)
        self.legacy_apk, self.legacy_version = legacy_apk, legacy_version
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def _scan(self) -> dict[str, dict[str, Any]]:
        """app name -> newest APK info found in the folder (cached by file mtime)."""
        found: dict[str, dict[str, Any]] = {}
        files = list(self.folder.glob("*.apk")) if self.folder.is_dir() else []
        if self.legacy_apk and Path(self.legacy_apk).is_file():
            files.append(Path(self.legacy_apk))
        if not self._cache:   # review C18 (2026-11-24): what earlier runs worked out, so a restart re-hashes nothing
            self._cache = self._load_meta()
        changed = False
        for f in files:
            try:
                st = f.stat()
                mt = st.st_mtime
                hit = self._cache.get(str(f))
                if hit is None or hit[0] != mt or hit[1].get("size") != st.st_size:
                    meta = manifest_info(f)
                    meta.update(size=st.st_size, sha256=hashlib.sha256(f.read_bytes()).hexdigest(), path=str(f))
                    self._cache[str(f)] = hit = (mt, meta)
                    changed = True
            except (OSError, ApkError):
                continue
            meta = hit[1]
            app = PACKAGES.get(meta["package"])
            if app and (app not in found or meta["version_code"] > found[app]["version_code"]):
                found[app] = meta
        if changed:
            self._save_meta()
        return found

    def _meta_file(self) -> Path:
        return self.folder / ".apk-meta.json"

    def _load_meta(self) -> dict[str, tuple[float, dict[str, Any]]]:
        try:
            raw = json.loads(self._meta_file().read_text(encoding="utf-8"))
            return {k: (float(v[0]), dict(v[1])) for k, v in raw.items()}
        except (OSError, ValueError, TypeError, IndexError, KeyError):
            return {}

    def _save_meta(self) -> None:
        try:
            tmp = self._meta_file().with_suffix(".tmp")
            tmp.write_text(json.dumps({k: [v[0], v[1]] for k, v in self._cache.items()}), encoding="utf-8")
            tmp.replace(self._meta_file())
        except OSError:
            pass

    def latest(self, app: str) -> dict[str, Any]:
        meta = self._scan().get(app)
        if meta is None:
            return {"app": app, "has_apk": False, "version": self.legacy_version if app == "phone" else ""}
        return {"app": app, "has_apk": True, "package": meta["package"], "version_code": meta["version_code"],
                "version_name": meta["version_name"], "version": meta["version_name"],
                "size": meta["size"], "sha256": meta["sha256"]}

    def chunk(self, app: str, offset: int, length: int) -> bytes:
        meta = self._scan().get(app)
        if meta is None:
            raise FileNotFoundError(app)
        length = max(1, min(int(length), CHUNK_MAX))
        with open(meta["path"], "rb") as f:
            f.seek(max(0, int(offset)))
            return f.read(length)

    def versions(self) -> dict[str, list[Any]]:
        """{app: [version_code, version_name]} for every app on offer — sent in each sync, so phones and
        watches see a new version (and can show "update available") as soon as it is published."""
        return {app: [m["version_code"], m["version_name"]] for app, m in self._scan().items()}

    # ---- an update sent from a phone: uploaded in pieces, checked, then published
    def _part(self, uid: str) -> Path:
        if not (8 <= len(uid) <= 64 and all(c in "0123456789abcdef" for c in uid)):
            raise ApkError("bad upload id")
        return self.folder / ".incoming" / f"{uid}.part"

    def upload_chunk(self, uid: str, offset: int, total: int, data: bytes) -> int:
        """Write one piece of an upload at `offset`; returns how many bytes are in so far."""
        if not 0 < total <= MAX_UPLOAD:
            raise ApkError(f"an app package must be under {MAX_UPLOAD // 2**20} MB")
        part = self._part(uid)
        part.parent.mkdir(parents=True, exist_ok=True)
        have = part.stat().st_size if part.exists() else 0
        if offset != have or offset + len(data) > total:
            raise ApkError(f"expected the piece at byte {have}")
        with open(part, "ab") as f:
            f.write(data)
        return have + len(data)

    def publish_upload(self, uid: str, sha256: str) -> dict[str, Any]:
        """Check an uploaded APK and offer it to every device: it must be one of the Homelab apps, newer
        than the one on offer, and signed with the same key (otherwise phones couldn't install it)."""
        part = self._part(uid)
        try:
            if not part.exists():
                raise ApkError("nothing was uploaded")
            if hashlib.sha256(part.read_bytes()).hexdigest() != sha256.lower():
                raise ApkError("the upload arrived damaged - send it again")
            meta = manifest_info(part)
            app = PACKAGES.get(meta["package"])
            if app is None:
                raise ApkError(f"{meta['package']} isn't one of the Homelab apps")
            current = self._scan().get(app)
            if current is not None:
                if meta["version_code"] <= current["version_code"]:
                    raise ApkError(f"the server already offers {app} {current['version_name']} "
                                   f"(code {current['version_code']}); this one is code {meta['version_code']}")
                old, new = signer_digest(current["path"]), signer_digest(part)
                if old and new != old:
                    raise ApkError("this package is signed with a different key than the one your devices have, "
                                   "so they couldn't install it")
            apk = part.with_suffix(".apk")
            part.replace(apk)
            try:
                return self.publish(apk)
            finally:
                apk.unlink(missing_ok=True)
        finally:
            part.unlink(missing_ok=True)

    def publish(self, apk: str | Path) -> dict[str, Any]:
        """Copy an APK into the folder under its app's name (replacing the older one)."""
        meta = manifest_info(apk)
        app = PACKAGES.get(meta["package"])
        if app is None:
            raise ApkError(f"{meta['package']} isn't one of the Homelab apps")
        # 2026-12-19: 3.87 and 3.88 were published with the test key and no phone could install them. `publish-app` now
        # refuses another key too, like an upload from a phone always did. A wanted key change: remove the old file first.
        current = self._scan().get(app)
        if current is not None and Path(current["path"]).resolve() != Path(apk).resolve():
            old, new = signer_digest(current["path"]), signer_digest(apk)
            if old and new != old:
                raise ApkError(f"not published: {app} {meta['version_name']} is signed with a different key than the one on offer, "
                               "so no device could install it. Build it with the Homelab signing key.")
        self.folder.mkdir(parents=True, exist_ok=True)
        dst = self.folder / {"phone": "homelab-phone.apk", "phone_testmode": "homelab-phone-testmode.apk", "watch": "homelab-watch.apk",
                             "finder": "watch-finder.apk", "books": "homelab-books.apk", "claude": "homelab-claude.apk", "notes": "homelab-notes.apk", "gallery": "homelab-gallery.apk", "localai": "homelab-localai.apk", "music": "homelab-music.apk", "video": "homelab-video.apk", "clawatch": "homelab-claudewatch.apk",
                             "tacticalface": "tactical-watchface.apk", "t1000": "t1000-companion.apk"}[app]
        if Path(apk).resolve() != dst.resolve():
            shutil.copyfile(apk, dst)
        return {"app": app, **meta, "path": str(dst)}


# --------------------------------------------------------------------------- desktop app bundle
# The desktop app (Python) updates itself file by file: the installers copy the newest `desktop/`
# folder to apps/desktop/; the app compares hashes and fetches what changed.
DESKTOP_EXT = {".py", ".html", ".js", ".json", ".css", ".bat", ".sh", ".png", ".svg", ".ico", ".txt"}


class DesktopBundle:
    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder)

    def manifest(self) -> dict[str, dict[str, Any]]:
        """{relative/path: {sha256, size}} for every file the app may receive."""
        out: dict[str, dict[str, Any]] = {}
        if not self.folder.is_dir():
            return out
        for f in sorted(self.folder.rglob("*")):
            rel = f.relative_to(self.folder).as_posix()
            if f.is_symlink() or not f.is_file() or f.suffix.lower() not in DESKTOP_EXT or any(
                    part.startswith(".") or part == "__pycache__" for part in rel.split("/")):
                continue
            data = f.read_bytes()
            out[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        return out

    def read(self, rel: str) -> bytes:
        if rel not in self.manifest():          # only listed files: no "..", no hidden, no other types
            raise FileNotFoundError(rel)
        return (self.folder / rel).read_bytes()
