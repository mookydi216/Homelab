"""The T1000-E card app's own key (scope "mesh", T1000E-homelab handoff §2.1): it can reach the mesh
data hub, its own app updates and card firmware, and nothing else - never files, photos, the PC or
Claude, whatever it claims to be. Needs fastapi + cryptography."""

from fastapi import FastAPI

import test_gate
from secure import Gate

app = FastAPI()


@app.get("/v1/overview")
async def overview() -> dict:
    return {"secret": "stats"}


@app.get("/v1/mesh/summary")
async def mesh_summary() -> dict:
    return {"card_position": None}


@app.post("/v1/mesh/ingest")
async def mesh_ingest() -> dict:
    return {"stored": 1}


@app.put("/v1/mesh/routes/card-1")
async def mesh_route_put() -> dict:
    return {"id": "card-1"}


@app.get("/v1/app/latest")
async def app_latest() -> dict:
    return {"app": "t1000", "has_apk": True}


@app.get("/v1/firmware/latest")
async def fw_latest() -> dict:
    return {"has_fw": False}


@app.get("/v1/cloud/list")
async def cloud_list() -> dict:
    return {"files": []}


MESH = "mesh-key-0123456789abcdefghijklm"
PATHS = (("GET", "/v1/mesh"), ("POST", "/v1/mesh"), ("PUT", "/v1/mesh"), ("DELETE", "/v1/mesh"),
        ("GET", "/v1/app/latest"), ("GET", "/v1/app/download"), ("GET", "/v1/firmware"))
test_gate.gate = Gate(app, test_gate.FULL, set(), lambda: "https://t.example", scopes={"mesh": (MESH, PATHS)})
call = test_gate.call
EXTRA = {"d": "card-1", "k": "phone"}  # claims to be a phone: must not matter - the key decides, not the claim


def test_mesh_key_reaches_the_mesh_hub_and_its_own_updates():
    assert call(MESH, "GET", "/v1/mesh/summary", extra=EXTRA) == (200, {"card_position": None})
    assert call(MESH, "POST", "/v1/mesh/ingest", extra=EXTRA)[0] == 200
    assert call(MESH, "PUT", "/v1/mesh/routes/card-1", extra=EXTRA)[0] == 200
    assert call(MESH, "GET", "/v1/app/latest", extra=EXTRA)[0] == 200
    assert call(MESH, "GET", "/v1/firmware/latest", extra=EXTRA)[0] == 200


def test_mesh_key_is_refused_everywhere_else():
    for method, path in (("GET", "/v1/overview"), ("GET", "/v1/cloud/list"), ("POST", "/v1/sync/chunk")):
        st, j = call(MESH, method, path, extra=EXTRA)
        assert st == 403 and "not allowed for a mesh" in j["detail"]
