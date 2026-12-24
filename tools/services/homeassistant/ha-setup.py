#!/usr/bin/env python3
"""Home Assistant first-start set-up without the web page (used by install-everything.sh).

  HA_PASSWORD=... python ha-setup.py <base-url> <out-file>

Does: onboarding (owner user HA_USER, the password from HA_PASSWORD), location / time zone /
currency from HA_COUNTRY, HA_TZ, HA_CURRENCY, HA_LAT, HA_LON (metric units); a long-lived access token
named "homelab"; the Wyoming voice pieces (whisper 10300, piper 10200, openwakeword 10400 on this
machine) and a "Local voice (<HA_VOICE_LANG>)" assistant using them (HA_TTS_LANG, e.g. en_US / pt_PT).
All HA_* values except HA_PASSWORD have defaults (see below); install-everything.sh sets them from
install.conf.
Writes HASS_TOKEN=... to <out-file> (mode 600). Never prints the password or the token.
Safe to run again: steps already done are skipped. Needs the "websockets" package
(the Homelab agent's Python has it: ~/.venvs/homelab-agent/bin/python).
"""
import asyncio
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

import websockets

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8123"
OUT = sys.argv[2] if len(sys.argv) > 2 else "ha-token.env"
PW = os.environ.get("HA_PASSWORD", "")
CID = BASE + "/"
USER = os.environ.get("HA_USER", "homelab")
NAME = os.environ.get("HA_NAME", USER.capitalize())
COUNTRY = os.environ.get("HA_COUNTRY", "US")
TZ = os.environ.get("HA_TZ", "UTC")
CURRENCY = os.environ.get("HA_CURRENCY", "EUR")
LAT = float(os.environ.get("HA_LAT", "0") or 0)
LON = float(os.environ.get("HA_LON", "0") or 0)
LANG = os.environ.get("HA_VOICE_LANG", "en")
TTS_LANG = os.environ.get("HA_TTS_LANG", "en_US")
WAKE = os.environ.get("HA_WAKE_WORD", "ok_nabu")
PIPE = f"Local voice ({LANG})"
WYOMING = [("127.0.0.1", 10300), ("127.0.0.1", 10200), ("127.0.0.1", 10400)]


def http(method, path, body=None, token=None, form=False):
    data = None
    headers = {}
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            txt = r.read().decode() or "null"
            return json.loads(txt)
    except urllib.error.HTTPError as e:
        say(f"{method} {path} -> {e.code} {e.read().decode(errors='replace')[:200]}")
        raise


def say(msg):
    print("  ha-setup: " + msg, flush=True)


async def ws_session(token):
    url = BASE.replace("http", "ws", 1) + "/api/websocket"
    ws = await websockets.connect(url, max_size=None, ping_interval=None)
    await ws.recv()
    await ws.send(json.dumps({"type": "auth", "access_token": token}))
    if json.loads(await ws.recv()).get("type") != "auth_ok":
        raise SystemExit("websocket login failed")
    n = [0]

    async def call(msg):
        n[0] += 1
        msg = dict(msg, id=n[0])
        await ws.send(json.dumps(msg))
        while True:
            r = json.loads(await ws.recv())
            if r.get("id") == n[0] and r.get("type") == "result":
                if not r.get("success"):
                    raise RuntimeError(f"{msg['type']}: {r.get('error')}")
                return r.get("result")
    return ws, call


async def main():
    steps = {s["step"]: s["done"] for s in http("GET", "/api/onboarding")}
    token = None
    if not PW:
        raise SystemExit("HA_PASSWORD is not set")
    if not steps.get("user"):
        try:
            code = http("POST", "/api/onboarding/users", {"client_id": CID, "name": NAME, "username": USER,
                                                           "password": PW, "language": "en"})["auth_code"]
            token = http("POST", "/auth/token", {"grant_type": "authorization_code", "code": code,
                                                  "client_id": CID}, form=True)["access_token"]
            say(f"owner user '{USER}' created")
        except urllib.error.HTTPError as e:
            if e.code != 400:
                raise
            # An earlier run made the user but was cut off before HA marked the step done.
            say(f"user '{USER}' already exists - logging in. The 'user' step stays open in HA's onboarding until"
                " \"user\" is added to /config/.storage/onboarding (see the Homelab handoff notes)")
    if token is None:
        # Log in with the normal login flow.
        flow = http("POST", "/auth/login_flow", {"client_id": CID, "handler": ["homeassistant", None],
                                                  "redirect_uri": CID})
        res = http("POST", "/auth/login_flow/" + flow["flow_id"], {"client_id": CID, "username": USER,
                                                                     "password": PW})
        if res.get("type") != "create_entry":
            raise SystemExit(f"login as {USER} failed (wrong password?)")
        token = http("POST", "/auth/token", {"grant_type": "authorization_code", "code": res["result"],
                                              "client_id": CID}, form=True)["access_token"]
    ws, call = await ws_session(token)
    try:
        await call({"type": "config/core/update", "country": COUNTRY, "currency": CURRENCY, "unit_system": "metric",
                    "time_zone": TZ, "language": "en", "location_name": "Home",
                    "latitude": LAT, "longitude": LON})
        say(f"location {COUNTRY} / {TZ}, metric, {CURRENCY}")
        for step, body in (("core_config", {}), ("analytics", {}),
                           ("integration", {"client_id": CID, "redirect_uri": CID + "?auth_callback=1"})):
            if not steps.get(step):
                try:
                    http("POST", "/api/onboarding/" + step, body, token=token)
                except urllib.error.HTTPError as e:
                    if e.code != 403:  # 403 = already done
                        raise
        say("onboarding finished")

        if not os.path.exists(OUT) or "HASS_TOKEN=" not in open(OUT).read():
            ll = await call({"type": "auth/long_lived_access_token", "client_name": "homelab", "lifespan": 3650})
            old = os.umask(0o077)
            with open(OUT, "a") as f:
                f.write("HASS_TOKEN=" + ll + "\n")
            os.umask(old)
            os.chmod(OUT, 0o600)
            say("long-lived token 'homelab' made (10 years)")

        entries = http("GET", "/api/config/config_entries/entry", token=token)
        have = {(e.get("title") or "") for e in entries if e.get("domain") == "wyoming"}
        have_ports = len(have)
        for host, port in WYOMING:
            if have_ports >= len(WYOMING):
                break
            for attempt in range(6):  # a service that is still loading its model answers "cannot connect"
                try:
                    flow = http("POST", "/api/config/config_entries/flow", {"handler": "wyoming",
                                                                             "show_advanced_options": False}, token=token)
                    r = http("POST", "/api/config/config_entries/flow/" + flow["flow_id"],
                             {"host": host, "port": port}, token=token)
                except urllib.error.HTTPError as e:
                    r = {"type": "failed", "reason": e.code}
                if r.get("type") != "form":
                    break
                http("DELETE", "/api/config/config_entries/flow/" + flow["flow_id"], token=token)
                await asyncio.sleep(10)
            say(f"wyoming {port}: {r.get('type')} {r.get('title') or r.get('reason') or r.get('errors') or ''}".rstrip())
        await asyncio.sleep(5)

        ents = await call({"type": "config/entity_registry/list"})
        ids = [e["entity_id"] for e in ents]
        stt = next((i for i in ids if i.startswith("stt.") and "whisper" in i), None)
        tts = next((i for i in ids if i.startswith("tts.") and "piper" in i), None)
        wake = next((i for i in ids if i.startswith("wake_word.")), None)
        pipes = await call({"type": "assist_pipeline/pipeline/list"})
        mine = next((p for p in pipes["pipelines"] if p["name"] == PIPE), None)
        if stt and tts and not mine:
            voice = None
            try:
                voices = await call({"type": "tts/engine/voices", "engine_id": tts, "language": TTS_LANG})
                vs = [v["voice_id"] for v in voices.get("voices") or []]
                voice = vs[0] if vs else None
            except RuntimeError:
                pass
            p = await call({"type": "assist_pipeline/pipeline/create", "name": PIPE,
                            "language": LANG, "conversation_engine": "conversation.home_assistant",
                            "conversation_language": LANG, "stt_engine": stt, "stt_language": LANG,
                            "tts_engine": tts, "tts_language": TTS_LANG, "tts_voice": voice,
                            "wake_word_entity": wake, "wake_word_id": WAKE if wake else None,
                            "prefer_local_intents": True})
            await call({"type": "assist_pipeline/pipeline/set_preferred", "pipeline_id": p["id"]})
            say(f"voice assistant '{PIPE}' made and set as the preferred one")
        elif mine:
            if wake and not mine.get("wake_word_entity"):
                upd = {k: v for k, v in mine.items() if k != "id"}
                upd.update(pipeline_id=mine["id"], wake_word_entity=wake, wake_word_id=WAKE)
                await call(dict(upd, type="assist_pipeline/pipeline/update"))
                say(f"wake word added to the '{PIPE}' assistant")
            else:
                say(f"voice assistant '{PIPE}' already there")
        else:
            say("voice entities not found yet (stt/tts) - make the assistant in Settings > Voice assistants")
    finally:
        await ws.close()


asyncio.run(main())
