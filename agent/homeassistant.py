"""Home Assistant module (F5): the agent talks to Home Assistant's REST API with a long-lived access
token that stays on this PC. Phones and watches get only the chosen entities' names and states, and
can switch / run only those.

Entities that can be shown: lights, switches, fans, input booleans, covers, locks (state only), sensors,
binary sensors, climate (state only), scenes, scripts and buttons.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

FETCH_MAX = 4 * 1024 * 1024
DOMAINS = ("light", "switch", "fan", "input_boolean", "cover", "lock", "sensor", "binary_sensor", "climate",
           "scene", "script", "button", "media_player")
TOGGLES = ("light", "switch", "fan", "input_boolean", "cover", "media_player")
RUNS = {"scene": ("scene", "turn_on"), "script": ("script", "turn_on"), "button": ("button", "press")}


class HAError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status


def _request(base: str, token: str, path: str, body: Any = None, timeout: float = 8) -> Any:
    if not base.startswith(("http://", "https://")):
        raise HAError(400, "set the Home Assistant address (http://homeassistant.local:8123)")
    if not token:
        raise HAError(400, "set a long-lived access token (Home Assistant → your profile → Security)")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method="POST" if data is not None else "GET",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(FETCH_MAX + 1)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise HAError(502, "Home Assistant refused the token (make a new long-lived token)") from None
        raise HAError(502, f"Home Assistant answered {e.code}") from None
    except (OSError, ValueError) as e:
        raise HAError(504, f"Home Assistant isn't answering ({type(e).__name__})") from None
    if len(raw) > FETCH_MAX:
        raise HAError(502, "Home Assistant sent too much")
    try:
        return json.loads(raw or b"null")
    except ValueError:
        raise HAError(502, "Home Assistant sent something that isn't JSON") from None


def states(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    data = _request(str(cfg.get("url", "")), str(cfg.get("token", "")), "/api/states")
    return [s for s in data if isinstance(s, dict) and "entity_id" in s] if isinstance(data, list) else []


def ability(entity_id: str) -> str:
    """What a tile can do with it: "toggle", "run" or "" (show the state only)."""
    domain = entity_id.split(".", 1)[0]
    return "toggle" if domain in TOGGLES else "run" if domain in RUNS else ""


def _brief(s: dict[str, Any]) -> dict[str, Any]:
    attrs = s.get("attributes") or {}
    eid = str(s["entity_id"])
    return {"id": eid, "name": str(attrs.get("friendly_name") or eid), "state": str(s.get("state", "")),
            "unit": str(attrs.get("unit_of_measurement") or ""), "can": ability(eid)}


def pickable(all_states: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every entity a manager could put on the tile, by domain then name."""
    out = [_brief(s) for s in all_states if str(s["entity_id"]).split(".", 1)[0] in DOMAINS]
    return sorted(out, key=lambda e: (e["id"].split(".", 1)[0], e["name"].lower()))


def tile_entities(cfg: dict[str, Any], all_states: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The chosen entities, in the chosen order (missing ones show as "unavailable")."""
    by_id = {str(s["entity_id"]): s for s in all_states}
    out = []
    for eid in chosen(cfg):
        s = by_id.get(eid)
        out.append(_brief(s) if s else {"id": eid, "name": eid, "state": "unavailable", "unit": "", "can": ""})
    return out


def state(cfg: dict[str, Any], entity_id: str) -> dict[str, Any]:
    """One entity's state record ({"state", "attributes", ...})."""
    data = _request(str(cfg.get("url", "")), str(cfg.get("token", "")), "/api/states/" + entity_id)
    return data if isinstance(data, dict) else {}


def call(cfg: dict[str, Any], domain: str, service: str, data: dict[str, Any]) -> None:
    """Run a Home Assistant service, e.g. call(cfg, "light", "turn_on", {"entity_id": ..., "brightness_pct": 40})."""
    _request(str(cfg.get("url", "")), str(cfg.get("token", "")), f"/api/services/{domain}/{service}", data)


def chosen(cfg: dict[str, Any]) -> list[str]:
    return [str(e) for e in (cfg.get("entities") or []) if isinstance(e, str) and "." in e][:40]


def service_for(entity_id: str, op: str, state: str = "") -> tuple[str, str]:
    """(domain, service) for an action on an entity. op: "toggle", "on", "off" or "run"."""
    domain = entity_id.split(".", 1)[0]
    if op == "run" and domain in RUNS:
        return RUNS[domain]
    if domain in TOGGLES and op in ("toggle", "on", "off"):
        if domain == "cover":
            if op == "toggle":
                op = "off" if state in ("open", "opening") else "on"
            return "cover", "open_cover" if op == "on" else "close_cover"
        return domain, {"toggle": "toggle", "on": "turn_on", "off": "turn_off"}[op]
    raise HAError(400, f"{entity_id} can't do '{op}'")


def act(cfg: dict[str, Any], entity_id: str, op: str) -> list[dict[str, Any]]:
    """Run the action, only on an entity the manager put on the tile. Returns the tile's entities after it."""
    if entity_id not in chosen(cfg):
        raise HAError(404, "that entity isn't on this tile")
    # only a cover needs to know where it stands now (open or close); the full list is read once, for the answer
    now = str(state(cfg, entity_id).get("state", "")) if entity_id.startswith("cover.") and op == "toggle" else ""
    domain, service = service_for(entity_id, op, now)
    call(cfg, domain, service, {"entity_id": entity_id})
    return tile_entities(cfg, states(cfg))


# --------------------------------------------------------------------------- status helpers
def domain_word(entity_id: str) -> str:
    """A friendly word for a Home Assistant entity's domain."""
    d = str(entity_id or "").split(".", 1)[0]
    return {"light": "light", "switch": "switch", "cover": "cover", "climate": "thermostat",
            "sensor": "sensor", "binary_sensor": "sensor", "media_player": "media player",
            "fan": "fan", "lock": "lock", "scene": "scene", "script": "script", "automation": "automation"}.get(d, d or "entity")


def entity_line(entity: dict[str, Any]) -> str:
    """One line for a tile entity: name, state and unit."""
    e = entity or {}
    state = str(e.get("state") or "?")
    unit = str(e.get("unit") or "")
    line = f"{e.get('name') or e.get('id') or '?'}: {state}" + (f" {unit}" if unit else "")
    if e.get("state") == "unavailable":
        line += " (unavailable)"
    return line


def action_word(can: str) -> str:
    """A plain word for what a tile can do with an entity."""
    return {"toggle": "on / off", "run": "can run", "": "state only"}.get(str(can), "state only")


def tile_summary(entities: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for a Home Assistant tile: count and available / unavailable entities."""
    rows = entities or []
    avail = sum(1 for e in rows if e.get("state") != "unavailable")
    actions = sum(1 for e in rows if e.get("can") in ("toggle", "run"))
    return {"total": len(rows), "available": avail, "actions": actions,
            "text": f"{avail} of {len(rows)} available, {actions} actionable"}


def entity_status(entity_id: str, value: str) -> str:
    """A short state line for an entity, for a notification."""
    return f"{domain_word(entity_id)}: {value or 'unknown'}"
