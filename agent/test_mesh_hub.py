import time

import cloud as cloud_mod
import mesh_hub as mh


def _hub(tmp_path):
    cloud = cloud_mod.CloudStore(str(tmp_path / "cloud"))
    return mh.MeshHub(tmp_path / "mesh.db", cloud, lambda: "owner")


def test_ingest_dedupes_by_device_kind_and_time(tmp_path):
    hub = _hub(tmp_path)
    events = [{"kind": "sos", "t": 100, "msg": "help"}]
    assert hub.ingest("card1", events) == 1
    assert hub.ingest("card1", events) == 0          # re-sent (offline queue retried) - not double-counted
    assert hub.ingest("card1", [{"kind": "sos", "t": 101, "msg": "help"}]) == 1


def test_positions_dedupe_on_src_and_time_and_feed_summary(tmp_path):
    hub = _hub(tmp_path)
    hub.add_positions("phone1", [{"src": "card", "t": 1, "lat": 1.0, "lon": 2.0}])
    hub.add_positions("phone1", [{"src": "card", "t": 1, "lat": 1.0, "lon": 2.0}])  # same (src,t): replace, not duplicate
    hub.add_positions("phone1", [{"src": "phone", "t": 2, "lat": 3.0, "lon": 4.0}])
    assert len(hub.positions("card")) == 1
    assert hub.latest_position("phone")["lat"] == 3.0
    s = hub.summary()
    assert s["card_position"]["lon"] == 2.0 and s["phone_position"]["lon"] == 4.0


def test_message_upsert_on_status_change_not_a_new_row(tmp_path):
    hub = _hub(tmp_path)
    hub.add_messages("phone1", [{"c": "general", "f": "!abc", "p": "42", "ts": 10, "s": "sent", "m": "hi"}])
    hub.add_messages("phone1", [{"c": "general", "f": "!abc", "p": "42", "ts": 10, "s": "delivered", "m": "hi"}])
    rows = hub.messages("general")
    assert len(rows) == 1 and rows[0]["s"] == "delivered"


def test_convs_lists_latest_title_and_count(tmp_path):
    hub = _hub(tmp_path)
    hub.add_messages("phone1", [{"c": "g1", "f": "!a", "p": "1", "ts": 1, "n": "General", "m": "hi"}])
    hub.add_messages("phone1", [{"c": "g1", "f": "!a", "p": "2", "ts": 2, "n": "General", "m": "again"}])
    convs = hub.convs()
    assert {k: convs[0][k] for k in ("conv", "title", "count", "last_ts")} == {"conv": "g1", "title": "General", "count": 2, "last_ts": 2}


def test_node_upsert_keeps_first_seen_but_updates_last_heard(tmp_path):
    hub = _hub(tmp_path)
    hub.upsert_nodes("phone1", [{"key": "m:1", "name": "Node A", "battery": 80}])
    time.sleep(0.01)
    hub.upsert_nodes("phone1", [{"key": "m:1", "name": "Node A", "battery": 60}])
    nodes = hub.nodes()
    assert len(nodes) == 1
    assert nodes[0]["battery"] == 60
    assert nodes[0]["first_seen"] <= nodes[0]["last_heard"]


def test_route_put_replace_list_download_delete(tmp_path):
    hub = _hub(tmp_path)
    gpx = b'<gpx><trk><trkseg><trkpt lat="1.0" lon="2.0"/><trkpt lat="1.001" lon="2.001"/></trkseg></trk></gpx>'
    row = hub.put_route("card-100", gpx, name="Morning walk", source="card", points=2)
    assert row["points"] == 2 and row["distance_m"] > 0

    bigger = gpx.replace(b"</trkseg>", b'<trkpt lat="1.002" lon="2.002"/></trkseg>')
    row2 = hub.put_route("card-100", bigger, name="Morning walk", source="card", points=3)  # the card synced more points
    routes = hub.routes()
    assert len(routes) == 1 and routes[0]["id"] == "card-100" and routes[0]["points"] == 3

    assert hub.route_gpx("card-100") == bigger
    (hub.cloud.profile_root("owner") / mh.ROUTES_DIR / "Morning_walk-card-100.gpx").unlink()     # removed by hand
    hub.put_route("card-100", bigger, name="Evening walk", source="card")
    assert [r["name"] for r in hub.routes()] == ["Evening walk"]
    hub.delete_route("card-100")
    assert hub.routes() == []
    assert hub.cloud.trash("owner")  # moved to trash, not hard-deleted


def test_hand_dropped_gpx_shows_up_without_being_uploaded(tmp_path):
    hub = _hub(tmp_path)
    folder = hub.cloud.profile_root("owner") / mh.ROUTES_DIR
    folder.mkdir(parents=True)
    (folder / "weekend.gpx").write_bytes(
        b'<gpx><trk><trkseg><trkpt lat="5" lon="6"/><trkpt lat="5.01" lon="6.01"/></trkseg></trk></gpx>')
    routes = hub.routes()
    assert len(routes) == 1 and routes[0]["source"] == "manual" and routes[0]["points"] == 2


def test_backup_keeps_only_the_last_ten(tmp_path):
    hub = _hub(tmp_path)
    for i in range(12):
        hub.save_backup(f"cfg-{i}".encode())
        time.sleep(0.001)
    folder = hub.cloud.profile_root("owner") / mh.BACKUPS_DIR
    assert len(list(folder.glob("backup-*.cfg"))) == 10


def test_prune_respects_each_retention_window(tmp_path):
    hub = _hub(tmp_path)
    now = int(time.time())
    hub.add_positions("p", [{"src": "card", "t": now - 200 * 86400, "lat": 1, "lon": 1}])
    hub.add_positions("p", [{"src": "card", "t": now, "lat": 2, "lon": 2}])
    hub.add_messages("p", [{"c": "g", "f": "a", "p": "1", "ts": now - 400 * 86400, "m": "old"}])
    hub.add_messages("p", [{"c": "g", "f": "a", "p": "2", "ts": now, "m": "new"}])
    hub.add_messages("p", [{"c": "g", "f": "a", "p": "3", "ts": (now - 400 * 86400) * 1000, "m": "old, as the app sends it"}])
    hub.add_positions("p", [{"src": "phone", "t": now * 1000, "lat": 3, "lon": 3}])
    hub.prune(messages_days=365, positions_days=90, telemetry_days=30)
    assert len(hub.positions("card")) == 1 and hub.positions("card")[0]["lat"] == 2
    assert len(hub.messages("g")) == 1 and hub.messages("g")[0]["m"] == "new"
    assert hub.latest_position("phone")["lat"] == 3 and hub.latest_position("nobody") is None
