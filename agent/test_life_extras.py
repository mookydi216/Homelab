import life_extras as x


def test_epic_free_now_and_upcoming():
    data = {"data": {"Catalog": {"searchStore": {"elements": [
        {"title": "Free Game", "productSlug": "free-game", "promotions": {"promotionalOffers": [{"promotionalOffers": [
            {"startDate": "2026-12-01T16:00:00.000Z", "endDate": "2026-12-08T16:00:00.000Z", "discountSetting": {"discountPercentage": 0}}]}]}},
        {"title": "Soon Game", "productSlug": "soon", "promotions": {"upcomingPromotionalOffers": [{"promotionalOffers": [
            {"startDate": "2026-12-08T16:00:00.000Z", "endDate": "2026-12-15T16:00:00.000Z", "discountSetting": {"discountPercentage": 0}}]}]}},
        {"title": "Sale", "promotions": {"promotionalOffers": [{"promotionalOffers": [
            {"startDate": "2026-12-01T16:00:00.000Z", "endDate": "2026-12-08T16:00:00.000Z", "discountSetting": {"discountPercentage": 50}}]}]}}]}}}}
    import time
    now = time.mktime((2026, 12, 3, 12, 0, 0, 0, 0, -1))
    r = x.parse_epic_free(data, now)
    assert [(g["title"], g["kind"]) for g in r] == [("Free Game", "free_now"), ("Soon Game", "upcoming")]
    assert r[0]["url"] == "https://store.epicgames.com/p/free-game"
    assert x.parse_epic_free({}, now) == []


def test_savepoint_parts_and_nikon():
    sp = x.savepoint("", {"place": "school"}, [{"task": "a"}, {"task": "b", "done": True}], ["Frieren ep 7"], ["KiCad"], now=1_000_000)
    assert sp["open_todos"] == ["a"] and sp["place"] == "school" and sp["was_watching"] == ["Frieren ep 7"]
    parts = [{"name": "ESP32-S3", "location": "drawer 4", "package": "module"}, {"name": "10k resistor", "location": "drawer 2", "tags": "0603"}]
    assert [p["name"] for p in x.parts_search(parts, "esp32 drawer")] == ["ESP32-S3"]
    assert x.parts_search(parts, "capacitor") == []
    assert x.nikon_plan(["Nikon_D5500", "home"], "Nikon_D5500", "home", False, 0) == "connect"
    assert x.nikon_plan(["home"], "Nikon_D5500", "home", False, 0) == "idle"
    assert x.nikon_plan([], "Nikon_D5500", "Nikon_D5500", False, 12) == "sync"
    assert x.nikon_plan([], "Nikon_D5500", "Nikon_D5500", False, 0) == "disconnect"
    cam = [{"name": "A.JPG", "size": 1, "date": "2026-12-01"}, {"name": "B.JPG", "size": 2, "date": "2026-12-02"}]
    assert [f["name"] for f in x.new_files(cam, {"A.JPG|1|2026-12-01"})] == ["B.JPG"]
    assert x.parse_nmcli_wifi("home\n\nNikon_D5500\nhome\n") == ["Nikon_D5500", "home"]
