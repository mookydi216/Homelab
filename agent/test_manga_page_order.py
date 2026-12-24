"""2026-12-23: chapters saved from Atsu had mixed-up pages. Its page order is checked before a chapter is saved."""
import os
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
import io
import random

import manga
from PIL import Image

SITE_IN_ORDER = manga._site_in_order


def pic(seed: int, w: int = 300, h: int = 450) -> bytes:
    rnd = random.Random(seed)
    im = Image.new("L", (17, 16))
    im.putdata([rnd.randrange(256) for _ in range(17 * 16)])
    out = io.BytesIO()
    im.resize((w, h)).save(out, "PNG")
    return out.getvalue()


def world(atsu, others, atsu_w=300, site_ok=False):
    """atsu = page seeds as the site sends them; others = {chapter id: page seeds in reading order}"""
    pages = {f"a{i}": pic(s, atsu_w, atsu_w * 3 // 2) for i, s in enumerate(atsu)}
    pages.update({f"{c}/{i}": pic(s) for c, ss in others.items() for i, s in enumerate(ss)})
    manga.manga_sources.shuffled_page_urls = lambda cid: [f"a{i}" for i in range(len(atsu))]
    manga._order_refs = lambda mid, num: list(others)
    manga._site_in_order = lambda src: site_ok
    manga._page_urls = lambda cid: [f"{cid}/{i}" for i in range(len(others[cid]))]
    manga._fetch_bytes = lambda u: pages[u]
    return lambda: manga._ordered_pages("atsu:X", {"chapter": "1"}, "atsu:X:1")


def test_shuffled_pages_are_put_in_order():
    assert world([3, 1, 4, 2], {"good": [1, 2, 3, 4]}, 600)() == ["a1", "a3", "a0", "a2"]


def test_the_wider_pictures_win():
    assert world([3, 1, 4, 2], {"good": [1, 2, 3, 4]}, 200)() == [f"good/{i}" for i in range(4)]


def test_a_page_that_is_not_recognised_uses_the_other_site():
    assert world([3, 1, 9, 2], {"good": [1, 2, 3, 4]}, 600)() == [f"good/{i}" for i in range(4)]


def test_the_next_site_is_tried_when_the_first_has_other_pages():
    assert world([2, 1], {"credits": [1, 2, 7], "good": [1, 2]}, 600)() == ["a1", "a0"]


def refused(fn):
    try:
        fn()
    except manga.MangaError as e:
        return "could not be checked" in str(e)
    return False


def test_without_a_second_site_the_order_must_be_checked():
    assert refused(world([1, 2], {}))
    assert world([1, 2], {}, site_ok=True)() == ["a0", "a1"]


def test_a_second_site_is_compared_even_when_the_site_is_believed():
    assert world([3, 1, 4, 2], {"good": [1, 2, 3, 4]}, 600, site_ok=True)() == ["a1", "a3", "a0", "a2"]


def test_numbered_files_out_of_order_are_refused():
    go = world([1, 2, 3], {}, site_ok=True)
    manga.manga_sources.shuffled_page_urls = lambda cid: [f"https://x/{i}.webp" for i in (1, 0, 2)]
    assert refused(go)
    manga.manga_sources.shuffled_page_urls = lambda cid: [f"https://x/{i}.webp" for i in (0, 1, 2)]
    assert len(go()) == 3


def test_known_chapters_decide_if_the_site_is_believed():
    asked = []

    def ask(answers):
        manga._ORDER_OK.clear()

        def urls(cid):
            asked.append(cid)
            v = answers.get(cid)
            if v is None:
                raise manga.manga_sources.SourceError("down")
            return [f"https://x/{n}.webp?v=1" for n in v]
        manga.manga_sources.shuffled_page_urls = urls
        return SITE_IN_ORDER("atsu")
    known = {k: [n + "-abc" if len(n) == 8 else n for n in v] for k, v in manga._ORDER_KNOWN["atsu"].items()}
    first = next(iter(known))
    assert ask(known)
    n = len(asked)
    assert SITE_IN_ORDER("atsu") and len(asked) == n          # the answer is kept for a while
    assert ask({k: v for k, v in known.items() if k != first})   # one chapter gone from the site is no problem
    assert not ask({**known, first: known[first][::-1]})      # one wrong order is
    assert not ask({first: known[first]}) and not ask({})      # and so is too little to go on


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
