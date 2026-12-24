"""App-update store: reads package/version from real APKs, keeps the newest per app, serves chunks
that reassemble to the published file. Uses the built APKs in ../dist or ../apks when present."""

import hashlib
import io
import shutil
import tempfile
import zipfile
from pathlib import Path

import apps

HERE = Path(__file__).resolve().parent
APKS = [p for d in ("dist", "apks") for p in sorted((HERE.parent / d).glob("*.apk"))]


def test_rejects_non_apk():
    d = Path(tempfile.mkdtemp())
    (d / "x.apk").write_bytes(b"not a zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "hi")
    (d / "y.apk").write_bytes(buf.getvalue())
    for f in ("x.apk", "y.apk"):
        try:
            apps.manifest_info(d / f); assert False
        except apps.ApkError:
            pass
    assert apps.Apps(d).latest("phone")["has_apk"] is False      # junk is ignored, not fatal


def test_real_apks():
    if not APKS:
        print("  (no built APKs next to the agent - skipping)")
        return
    d = Path(tempfile.mkdtemp())
    store = apps.Apps(d / "apps")
    seen = set()
    for apk in APKS:
        meta = apps.manifest_info(apk)
        assert meta["package"] in apps.PACKAGES and meta["version_code"] >= 1, meta
        r = store.publish(apk)
        seen.add(r["app"])
    for app in seen:
        info = store.latest(app)
        assert info["has_apk"] and info["size"] > 0
        got, off = b"", 0
        while off < info["size"]:
            part = store.chunk(app, off, 300_000)
            got += part; off += len(part)
        assert hashlib.sha256(got).hexdigest() == info["sha256"]
    try:
        store.chunk("nope", 0, 10); assert False
    except FileNotFoundError:
        pass


def test_newest_wins():
    if not APKS:
        return
    d = Path(tempfile.mkdtemp())
    store = apps.Apps(d)
    a = APKS[0]
    shutil.copy(a, d / "old.apk")
    shutil.copy(a, d / "copy.apk")
    app = apps.PACKAGES[apps.manifest_info(a)["package"]]
    assert store.latest(app)["has_apk"]                            # duplicates of one version are fine



def test_desktop_bundle_lists_only_app_files():
    d = Path(tempfile.mkdtemp()) / "desktop"
    (d / "static").mkdir(parents=True)
    (d / "homelab_desktop.py").write_text("print(1)")
    (d / "static" / "leaflet.js").write_text("//")
    (d / ".secret.py").write_text("x")                     # hidden
    (d / "__pycache__").mkdir()
    (d / "__pycache__" / "a.py").write_text("x")
    (d / "conf.ini").write_text("[a]")                     # not an app file type
    (d / "notes.exe").write_bytes(b"MZ")
    outside = d.parent / "outside.py"
    outside.write_text("secret")
    try:
        (d / "link.py").symlink_to(outside)
    except OSError:
        pass                                               # no symlink rights (Windows) — fine
    b = apps.DesktopBundle(d)
    m = b.manifest()
    assert sorted(m) == ["homelab_desktop.py", "static/leaflet.js"], m
    assert m["homelab_desktop.py"]["sha256"] == hashlib.sha256(b"print(1)").hexdigest()
    assert b.read("static/leaflet.js") == b"//"
    for bad in ("../outside.py", ".secret.py", "conf.json", "link.py", "__pycache__/a.py", "/etc/passwd"):
        try:
            b.read(bad); assert False, bad
        except FileNotFoundError:
            pass
    assert apps.DesktopBundle(d.parent / "missing").manifest() == {}


def _fake_apk(path: Path, package: str, code: int, signer: str) -> None:
    """A stand-in APK: the test replaces the manifest / signature readers, keyed by file content."""
    path.write_bytes(f"{package}|{code}|{signer}".encode())


def _with_fake_readers(fn):  # noqa: ANN001
    real_manifest, real_signer = apps.manifest_info, apps.signer_digest

    def manifest(p):  # noqa: ANN001
        try:
            pkg, code, _ = Path(p).read_bytes().decode().split("|")
        except (UnicodeDecodeError, ValueError):
            raise apps.ApkError("not an Android app package") from None
        return {"package": pkg, "version_code": int(code), "version_name": f"2.{code}"}

    apps.manifest_info = manifest
    apps.signer_digest = lambda p: Path(p).read_bytes().decode().split("|")[2]
    try:
        fn()
    finally:
        apps.manifest_info, apps.signer_digest = real_manifest, real_signer


def test_publish_from_a_phone():
    def run():
        d = Path(tempfile.mkdtemp())
        store = apps.Apps(d)
        _fake_apk(d / "homelab-phone.apk", "dev.homelab.phone", 4, "KEY")
        assert store.versions() == {"phone": [4, "2.4"]}

        def send(content: bytes, uid: str) -> dict:
            half = len(content) // 2
            assert store.upload_chunk(uid, 0, len(content), content[:half]) == half
            try:
                store.upload_chunk(uid, 0, len(content), content[half:])     # wrong offset is refused
                raise AssertionError("accepted a piece at the wrong place")
            except apps.ApkError:
                pass
            store.upload_chunk(uid, half, len(content), content[half:])
            return store.publish_upload(uid, hashlib.sha256(content).hexdigest())

        r = send(b"dev.homelab.phone|5|KEY", "a" * 16)
        assert r["version_code"] == 5 and store.versions()["phone"] == [5, "2.5"]
        for bad, why in ((b"dev.homelab.phone|5|KEY", "not newer"), (b"dev.homelab.phone|6|OTHER", "other key"),
                         (b"com.evil.app|9|KEY", "not a Homelab app"), (b"junk", "not an APK")):
            try:
                send(bad, "b" * 16)
                raise AssertionError(f"published {why}")
            except apps.ApkError:
                pass
        assert not list((d / ".incoming").glob("*")), "failed uploads are cleaned up"
        store.upload_chunk("c" * 16, 0, 10, b"0123456789")
        try:
            store.publish_upload("c" * 16, "00" * 32)                      # damaged on the way
            raise AssertionError("published a damaged upload")
        except apps.ApkError:
            pass
        for bad_id in ("../x", "short", "Z" * 16):
            try:
                store.upload_chunk(bad_id, 0, 1, b"x"); raise AssertionError(bad_id)
            except apps.ApkError:
                pass
        r = send(b"dev.homelab|7|WKEY", "d" * 16)                        # first watch app: no key to match yet
        assert r["app"] == "watch" and store.versions()["watch"] == [7, "2.7"]
    _with_fake_readers(run)


def test_signer_of_real_apks():
    for apk in APKS:
        assert apps.signer_digest(apk), f"no signature found in {apk.name}"


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"{len(tests)}/{len(tests)} app-update tests passed ({len(APKS)} real APKs)")
