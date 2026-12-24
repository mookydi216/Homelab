"""Tests for the twenty-fourth batch of TestMode-only improvements. Run: python test_improvements_batch24.py"""
from __future__ import annotations

import arr
import homeassistant
import immich
import jellyfin


# --------------------------------------------------------------------------- jellyfin
def test_jellyfin_media_item_counts_lines():
    assert jellyfin.media_word("Movie") == "film"
    assert jellyfin.media_word("Series") == "series"
    assert jellyfin.media_word("weird") == "weird"
    assert jellyfin.media_word("") == "item"
    assert jellyfin.item_line({"name": "Alien", "type": "Movie", "year": 1979}) == "Alien - film (1979)"
    assert jellyfin.item_line({}) == "? - item"
    c = jellyfin.counts_text({"movies": 3, "series": 2, "episodes": 10, "songs": 5})
    assert c == "3 films, 2 series, 10 episodes, 5 songs"
    assert jellyfin.counts_text({}) == "0 films, 0 series, 0 episodes, 0 songs"


def test_jellyfin_playing_overview():
    line = jellyfin.playing_line({"user": "Ana", "title": "Alien", "paused": True, "transcoding": True})
    assert line == "Ana: Alien - paused - transcoding"
    assert jellyfin.playing_line({"series": "Show", "user": "Bob"}) == "Bob: Show"
    s = jellyfin.overview_summary({"counts": {"movies": 3, "series": 2}, "playing": [{}, {}], "errors": ["x"]})
    assert s == {"items": 5, "playing": 2, "errors": 1, "text": "5 items, 2 watching, 1 error"}
    assert jellyfin.overview_summary({}) == {"items": 0, "playing": 0, "errors": 0, "text": "0 items, 0 watching"}


# --------------------------------------------------------------------------- immich
def test_immich_person_people_lines():
    assert immich.person_line({"name": "Ana", "faces": 3}) == "Ana - 3 faces"
    assert immich.person_line({"name": "Ana", "faces": 1, "favorite": True}) == "Ana - 1 face (favourite)"
    assert immich.person_line({"hidden": True}) == "Unnamed - ? faces (hidden)"
    s = immich.people_summary({"people": [{"hidden": False}, {"hidden": True}], "total": 5, "hidden": 1, "more": True})
    assert s == {"total": 5, "shown": 1, "hidden": 1, "text": "1 shown of 5 people (more)"}
    assert immich.people_summary({})["text"] == "0 shown of 0 people"


def test_immich_usage_status_merge():
    assert immich.usage_text(None) == "unknown"
    assert immich.usage_text(2.5) == "2.5 GB"
    assert immich.usage_text(0.5) == "512 MB"
    assert immich.status_line({"version": "3.4.1", "photos": 100, "people": 9}) == "Immich 3.4.1 · 100 photos · 9 people"
    assert immich.status_line({}) == "Immich ?"
    assert immich.merge_line({"merged": ["a", "b"], "failed": []}) == "2 persons merged"
    assert immich.merge_line({"merged": ["a"], "failed": [{"id": "x"}]}) == "1 person merged, 1 failed"


# --------------------------------------------------------------------------- homeassistant
def test_ha_domain_entity_action_words():
    assert homeassistant.domain_word("light.kitchen") == "light"
    assert homeassistant.domain_word("binary_sensor.door") == "sensor"
    assert homeassistant.domain_word("media_player.tv") == "media player"
    assert homeassistant.domain_word("") == "entity"
    assert homeassistant.entity_line({"name": "Temp", "state": "21", "unit": "C"}) == "Temp: 21 C"
    assert homeassistant.entity_line({"id": "x", "state": "unavailable"}) == "x: unavailable (unavailable)"
    assert homeassistant.action_word("toggle") == "on / off"
    assert homeassistant.action_word("run") == "can run"
    assert homeassistant.action_word("") == "state only"


def test_ha_tile_summary_entity_status():
    s = homeassistant.tile_summary([{"state": "on", "can": "toggle"}, {"state": "unavailable", "can": ""}])
    assert s == {"total": 2, "available": 1, "actions": 1, "text": "1 of 2 available, 1 actionable"}
    assert homeassistant.tile_summary([])["text"] == "0 of 0 available, 0 actionable"
    assert homeassistant.entity_status("light.kitchen", "on") == "light: on"
    assert homeassistant.entity_status("sensor.x", "") == "sensor: unknown"


# --------------------------------------------------------------------------- arr
def test_arr_health_progress_lines():
    assert arr.health_word({}) == "unknown"
    assert arr.health_word({"version": "5.0"}) == "healthy"
    assert arr.health_word({"issues": ["disk full"]}) == "issues"
    assert arr.progress_text(45.7) == "45%"
    assert arr.progress_text(-5) == "0%"
    assert arr.progress_text(200) == "100%"


def test_arr_app_items_queue_summary():
    s = arr.app_summary({"app": "radarr", "version": "5.0", "queue": 3})
    assert s == {"app": "Movies (Radarr)", "version": "5.0", "queue": 3, "issues": 0, "health": "healthy",
                 "text": "Movies (Radarr) - healthy - 3 in queue"}
    it = arr.items_summary([{"has_file": True}, {"has_file": False}])
    assert it == {"total": 2, "on_disk": 1, "wanted": 1, "text": "1 of 2 on disk"}
    q = arr.queue_summary([{"state": "downloading"}, {"state": "error"}, {"status": "queued"}])
    assert q == {"total": 3, "downloading": 1, "errors": 1, "text": "3 queued, 1 downloading, 1 error"}
    assert arr.queue_summary([])["text"] == "0 queued, 0 downloading"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
