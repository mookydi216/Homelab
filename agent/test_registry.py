"""Model / Docker image search parsers and the image-name guard (2026-11-30)."""
import registry as rr

PAGE = '''<ul><li class="x"><a href="/library/qwen3.8" class="g"><h2><span>qwen3.8</span></h2>
<span class="flex-none" title="Updated November 8, 2026">3w</span>
<span  class="inline-flex items-center rounded-md bg-indigo-50">tools</span>
<p class="mt-1">Qwen3.8 delivers gains.</p><span title="7,839,411 downloads">7.8M</span></a></li>
<li class="x"><a href="/library/gemma3">gemma3</a><p>Google &amp; friends</p></li></ul>'''


def test_parse_ollama():
    rows = rr.parse_ollama(PAGE)
    assert [r["name"] for r in rows] == ["qwen3.8", "gemma3"]
    assert rows[0]["pulls"] == "7,839,411" and rows[0]["tags"] == ["tools"] and rows[0]["updated"] == "November 8, 2026"
    assert rows[1]["description"] == "Google & friends"


def test_parse_hub():
    rows = rr.parse_hub({"results": [{"repo_name": "jellyfin/jellyfin", "short_description": "Media", "star_count": 3,
                                      "pull_count": 9, "is_official": False}, {"repo_name": ""}]})
    assert rows == [{"name": "jellyfin/jellyfin", "description": "Media", "stars": 3, "pulls": 9, "official": False}]


def test_image_names():
    for ok in ("nginx", "jellyfin/jellyfin:10.11", "ghcr.io/x/y" if False else "library/redis:7-alpine"):
        assert rr._IMAGE.fullmatch(ok)
    for bad in ("nginx; rm -rf /", "../x", "UPPER", "a b", "-x"):
        assert not rr._IMAGE.fullmatch(bad)
