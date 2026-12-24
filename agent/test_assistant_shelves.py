import assistant_shelves as sh

T = 600_000_000


def test_shelves_from_library():
    movies = [{"Id": "a", "Name": "Short One", "RunTimeTicks": 80 * T, "Genres": ["Drama"], "UserData": {"Played": False}},
              {"Id": "b", "Name": "Long Epic", "RunTimeTicks": 170 * T, "Genres": ["Drama"], "UserData": {}},
              {"Id": "c", "Name": "Cozy", "RunTimeTicks": 100 * T, "Genres": ["Comedy"], "CommunityRating": 7.8, "UserData": {}},
              {"Id": "d", "Name": "Seen Short", "RunTimeTicks": 70 * T, "UserData": {"Played": True}}]
    series = [{"Id": "s1", "Name": "Half Done", "UserData": {"UnplayedItemCount": 4, "PlayedPercentage": 50}},
              {"Id": "s2", "Name": "Untouched", "UserData": {"UnplayedItemCount": 10, "PlayedPercentage": 0}}]
    got = {s["name"]: [i["title"] for i in s["items"]] for s in sh.shelves(movies, series)}
    assert got["Short films under 90 minutes"] == ["Short One"]
    assert got["Rainy-day comfort"] == ["Cozy"] and got["Series to finish"] == ["Half Done"]
    assert sh.shelves([], []) == []
