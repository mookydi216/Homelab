"""Runs against the exported server: a watch reports, the finder reads, a stranger is refused."""
import os
import sys
import tempfile

os.environ["LOCATOR_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "agent"))

from fastapi.testclient import TestClient  # noqa: E402

import run  # noqa: E402,F401
from server_app import TOKEN, app  # noqa: E402


def test_report_and_view():
    c = TestClient(app)
    h = {"authorization": f"Bearer {TOKEN}", "x-device-id": "w1", "x-device-kind": "watch"}
    assert c.post("/v1/locator/report", json={"lat": 41.1, "lon": -8.6, "batt": 77, "name": "Watch"}, headers=h).status_code == 200
    v = c.get("/v1/locator", headers={**h, "x-device-id": "f1", "x-device-kind": "finder"}).json()
    assert v["watch"]["id"] == "w1"
    assert c.get("/v1/locator").status_code == 401
