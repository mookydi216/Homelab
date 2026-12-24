"""The e-ink reader's own key (scope "reader"): it can list/read books and sync the reading position and nothing
else, whatever it claims to be. Pairing with the five words hands it that key. Needs fastapi + cryptography."""

import base64
import hashlib
import hmac
import json

from fastapi import FastAPI

import test_gate
from secure import Gate

app = FastAPI()


@app.get("/v1/library/books")
async def books() -> dict:
    return {"items": [{"id": "b1", "title": "Moby Dick", "ext": "epub", "size": 1234}]}


@app.get("/v1/library/books/{iid}/read")
async def read(iid: str) -> dict:
    return {"iid": iid}


@app.get("/v1/reader/books")
async def rbooks() -> dict:
    return {"books": []}


@app.post("/v1/reader/pos")
async def rpos() -> dict:
    return {"ok": True}


@app.get("/v1/books/state")
async def state() -> dict:
    return {"pos": {}}


@app.put("/v1/books/state")
async def state_put() -> dict:
    return {"ok": True}


@app.get("/v1/overview")
async def overview() -> dict:
    return {"secret": "stats"}


@app.get("/v1/library/movies")
async def movies() -> dict:
    return {"items": []}


READER = "reader-key-0123456789abcdefghij"
PATHS = (("GET", "/v1/reader"), ("POST", "/v1/reader"), ("GET", "/v1/library/books"))
test_gate.gate = Gate(app, test_gate.FULL, set(), lambda: "https://t.example", scopes={"reader": (READER, PATHS)})
call = test_gate.call
EXTRA = {"d": "eink-1", "k": "phone"}        # claims to be a phone: must not matter


def test_reader_key_reaches_only_the_books():
    assert call(READER, "GET", "/v1/library/books", extra=EXTRA)[0] == 200
    assert call(READER, "GET", "/v1/library/books/b1/read?off=0", extra=EXTRA) == (200, {"iid": "b1"})
    assert call(READER, "GET", "/v1/reader/books", extra=EXTRA)[0] == 200
    assert call(READER, "POST", "/v1/reader/pos", extra=EXTRA)[0] == 200


def test_reader_key_is_refused_everywhere_else():
    for method, path in (("GET", "/v1/overview"), ("GET", "/v1/library/movies"), ("GET", "/v1/books/state"), ("PUT", "/v1/books/state")):
        st, j = call(READER, method, path, extra=EXTRA)
        assert st == 403 and "not allowed for a reader" in j["detail"]
