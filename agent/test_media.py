"""Tests for media.py — run: python test_media.py. The pure validator + fallbacks are tested with or
without Pillow; the actual image ops run only where Pillow is installed."""
from __future__ import annotations

import media
from media import MediaUnavailable, normalize_ops, suggest_name


def test_normalize_ok():
    r = normalize_ops({"format": "JPG", "max_dim": 800, "quality": 80, "rotate": 450,
                       "brightness": 1.2, "contrast": 0.9, "saturation": 1.5})
    assert r["format"] == "jpeg" and r["max_dim"] == 800 and r["quality"] == 80
    assert r["rotate"] == 90  # 450 % 360
    assert r["brightness"] == 1.2 and r["saturation"] == 1.5


def test_normalize_rejects_bad():
    for bad in ({"format": "svg"}, {"quality": 0}, {"quality": 101}, {"max_dim": 5},
                {"rotate": 45}, {"brightness": 9}):
        try:
            normalize_ops(bad); assert False, f"should reject {bad}"
        except ValueError:
            pass


def test_normalize_empty():
    assert normalize_ops({}) == {}


def test_suggest_name():
    assert suggest_name("photos/img.jpg", "png") == "photos/img_edited.png"
    assert suggest_name("a/b/c.heic", "jpeg") == "a/b/c_edited.jpg"
    assert suggest_name("x.png", None) == "x_edited.png"


def test_ops_without_pillow_raise_clearly():
    if media.available():
        print("  (Pillow present — skipping the unavailable-path assertions)")
        return
    for call in (lambda: media.info("x.jpg"),
                 lambda: media.edit_copy("a.jpg", "b.jpg", {"max_dim": 100})):
        try:
            call(); assert False
        except MediaUnavailable as e:
            assert "Pillow" in str(e)


def test_roundtrip_if_pillow():
    if not media.available():
        print("  (Pillow absent — skipping the real image round-trip)")
        return
    import tempfile
    from pathlib import Path
    from PIL import Image
    d = Path(tempfile.mkdtemp())
    src = d / "src.png"
    Image.new("RGB", (400, 300), (10, 120, 200)).save(src)
    out = media.edit_copy(str(src), str(d / "out.jpg"), {"format": "jpeg", "max_dim": 100, "quality": 70})
    assert out["width"] <= 100 and out["height"] <= 100 and Path(out["path"]).exists()
    assert src.exists(), "original must be untouched"
    meta = media.info(str(src))
    assert meta["width"] == 400 and meta["format"] == "png"


def test_stack_validation_pure():
    for bad in ({"paths": ["a"]}, {"paths": ["a", "a"]}, {"paths": ["a", "b"], "mode": "blur"},
                {"paths": ["a", "b"], "format": "gif"}, {"paths": [str(i) for i in range(40)]}):
        try:
            media.normalize_stack(bad); assert False, bad
        except ValueError:
            pass
    ok = media.normalize_stack({"paths": ["a.jpg", "b.jpg"], "mode": "MEDIAN", "format": "jpg"})
    assert ok["mode"] == "median" and ok["format"] == "jpeg" and ok["align"] is True
    assert media.stack_name("Photos/IMG_1.jpg", "median", "png") == "Photos/IMG_1_stack_median.png"
    assert media.convert_name("Photos/IMG_1.HEIC", "jpeg") == "Photos/IMG_1.jpg"


def _scene(np, h=240, w=320, seed=1):
    """A textured scene (so alignment has something to lock onto)."""
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 255, (h // 8, w // 8, 3)).astype(np.uint8)
    return np.kron(base, np.ones((8, 8, 1), dtype=np.uint8))


def test_stack_if_numpy():
    try:
        import numpy as np
    except ImportError:
        print("  (numpy absent — skipping real stacking)")
        return
    if not media.available():
        return
    import tempfile
    from pathlib import Path
    from PIL import Image
    d = Path(tempfile.mkdtemp())
    scene = _scene(np)
    rng = np.random.default_rng(7)
    paths = []
    for i in range(5):
        noisy = (scene.astype(np.int16) + rng.integers(-40, 41, scene.shape)).clip(0, 255).astype(np.uint8)
        if i == 2:
            noisy[100:140, 100:140] = 255          # a "passer-by" in one frame only
        Image.fromarray(noisy).save(d / f"f{i}.png")
        paths.append(str(d / f"f{i}.png"))
    # mean: less noise than any single frame
    r = media.stack(paths, str(d / "mean.png"), {"mode": "mean", "align": False, "format": "png"})
    mean = np.asarray(Image.open(r["path"])).astype(np.int16)
    single = np.asarray(Image.open(paths[0])).astype(np.int16)
    def err(a):  # noqa: ANN001, ANN202 - rows without the passer-by
        return np.abs(a[:90] - scene[:90]).mean()

    assert err(mean) < err(single) * 0.6, (err(mean), err(single))
    # median: the passer-by is gone
    r = media.stack(paths, str(d / "median.png"), {"mode": "median", "align": False, "format": "png"})
    med = np.asarray(Image.open(r["path"])).astype(np.int16)
    assert np.abs(med[100:140, 100:140] - scene[100:140, 100:140]).mean() < 25
    # lighten keeps the passer-by's white square
    r = media.stack(paths, str(d / "light.png"), {"mode": "lighten", "align": False, "format": "png"})
    assert np.asarray(Image.open(r["path"]))[110, 110].min() == 255
    # alignment: frames shifted by a few pixels line back up
    shifted = []
    for i, (dy, dx) in enumerate([(0, 0), (6, -4), (-5, 9)]):
        big = _scene(np, 264, 344, seed=3)
        crop = big[10 + dy:250 + dy, 10 + dx:330 + dx]
        Image.fromarray(np.ascontiguousarray(crop)).save(d / f"s{i}.png")
        shifted.append(str(d / f"s{i}.png"))
    r = media.stack(shifted, str(d / "aligned.png"), {"mode": "median", "align": True, "format": "png"})
    out = np.asarray(Image.open(r["path"]))
    assert out.shape[:2] == (240 - 11, 320 - 13), (out.shape, r["shifts"])
    # lined up correctly <=> the result is an exact crop of the true scene
    assert any(np.array_equal(out, big[oy:oy + out.shape[0], ox:ox + out.shape[1]])
               for oy in range(0, 30) for ox in range(0, 30)), r["shifts"]
    assert all(Path(p).exists() for p in shifted), "originals untouched"
    try:
        media.stack(paths[:1] + [paths[0]], str(d / "x.png"), {}); assert False
    except ValueError:
        pass


def test_normalize_new_ops():
    r = normalize_ops({"width": 1920, "flip": "VH", "crop": {"x": 0.1, "y": 0, "w": 0.5, "h": 1},
                       "warmth": 0.4, "hue": -30, "exposure": 0.5, "filter": "sepia", "blur": 2,
                       "scale": 50, "strip_meta": 1, "format": "same", "brightness": 1.0})
    assert r["width"] == 1920 and r["flip"] == "hv" and r["crop"]["w"] == 0.5 and r["filter"] == "sepia"
    assert r["scale"] == 50 and r["strip_meta"] is True
    assert "format" not in r and "brightness" not in r  # "same" / unchanged values are dropped
    for bad in ({"crop": {"x": 0.8, "y": 0, "w": 0.5, "h": 1}}, {"crop": {"x": 0}}, {"flip": "x"},
                {"filter": "glow"}, {"warmth": 2}, {"hue": 400}, {"width": 5}, {"scale": 0.5}):
        try:
            normalize_ops(bad); assert False, f"should reject {bad}"
        except ValueError:
            pass
    assert media.default_format("a/IMG_1.HEIC", {})["format"] == "jpeg"
    assert media.default_format("a/x.png", {}) == {}


def test_edit_geometry_colour_and_output_if_pillow():
    if not media.available():
        return
    import io
    import tempfile
    from pathlib import Path
    from PIL import Image
    d = Path(tempfile.mkdtemp())
    src = d / "src.png"
    im = Image.new("RGBA", (400, 200), (200, 50, 50, 255))
    im.putpixel((0, 0), (0, 0, 255, 0))      # one transparent pixel
    im.save(src)
    # crop the left half, flip, then 100 px wide (height follows), as a JPEG on white
    out = media.edit_copy(str(src), str(d / "a.jpg"), {"crop": {"x": 0, "y": 0, "w": 0.5, "h": 1},
                                                       "flip": "h", "width": 100, "filter": "bw"})
    assert (out["width"], out["height"]) == (100, 100) and out["format"] == "jpeg"
    with Image.open(out["path"]) as o:
        assert o.mode == "L"
    # quality without a format: the format comes from the file name
    out = media.edit_copy(str(src), str(d / "b.webp"), {"quality": 40, "warmth": 0.5, "hue": 20})
    assert out["format"] == "webp" and Path(out["path"]).exists()
    # both sizes + fit keeps the proportions inside the box
    out = media.edit_copy(str(src), str(d / "c.png"), {"width": 100, "height": 100, "fit": True})
    assert (out["width"], out["height"]) == (100, 50)
    # a sideways phone photo (EXIF orientation 6) is stood upright
    exif = Image.Exif(); exif[0x0112] = 6
    Image.new("RGB", (300, 100), "white").save(d / "side.jpg", exif=exif.tobytes())
    out = media.edit_copy(str(d / "side.jpg"), str(d / "up.jpg"), {"quality": 80})
    assert (out["width"], out["height"]) == (100, 300)
    with Image.open(out["path"]) as o:
        assert o.getexif().get(0x0112, 1) == 1
    jpg = media.preview(str(src), {"blur": 10, "crop": {"x": 0, "y": 0, "w": 0.5, "h": 1}}, 128)
    with Image.open(io.BytesIO(jpg)) as p:
        assert p.format == "JPEG" and max(p.size) <= 128


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} media tests passed ({'Pillow present' if media.available() else 'Pillow absent'})")
