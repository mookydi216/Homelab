"""Pluggable modules for external projects (Pillar 8).

A module is a small piece of metadata the manager registers — a weather station, a camera, an alarm,
a link, a sensor — with a free-form `config` (URL, topic, pins…) and a list of which profiles may see
it. Clients render one tile per visible module and know how to talk to its `config`. The manager sees
and manages everything; a normal profile sees only the modules shared with it (or shared with everyone).

Pure logic + a JSON state file, so it is fully unit-testable. Delivering modules "over the air" is just
the manager adding/enabling them here; clients pick them up on their next sync.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterable, Optional

import jsonfile

# Free-form, but a known set helps clients pick an icon/renderer.
KINDS = ("weather", "camera", "alarm", "sensor", "link", "homeassistant", "custom")
SECRET_KEYS = ("token",)  # config values never sent back, not even to a manager (F5)


MASK = "•••"


def masked(config: dict[str, Any]) -> dict[str, Any]:
    return {k: (MASK if k in SECRET_KEYS and v else v) for k, v in config.items()}


class Modules:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.state: dict[str, Any] = {"modules": {}}
        if self.path.exists():
            self.state.update(json.loads(self.path.read_text()))
            self.state.setdefault("modules", {})

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=2)

    def add(self, mid: str, name: str, kind: str = "custom", config: Optional[dict[str, Any]] = None,
            profiles: Optional[Iterable[str]] = None) -> dict[str, Any]:
        mid = (mid or "").strip()
        if not mid:
            raise ValueError("a module id is required")
        self.state["modules"][mid] = {
            "name": name or mid, "kind": kind if kind in KINDS else "custom",
            "config": dict(config or {}), "enabled": True,
            "profiles": sorted(set(profiles or [])),  # empty = visible to everyone
            "added": int(time.time()),
        }
        self._save()
        return self.state["modules"][mid]

    def remove(self, mid: str) -> None:
        self.state["modules"].pop(mid, None)
        self._save()

    def enable(self, mid: str, enabled: bool) -> None:
        self._get(mid)["enabled"] = bool(enabled)
        self._save()

    def set_profiles(self, mid: str, profiles: Iterable[str]) -> None:
        self._get(mid)["profiles"] = sorted(set(profiles))
        self._save()

    def set_config(self, mid: str, config: dict[str, Any]) -> None:
        """Replace the config; a secret (`token`) left out or sent back masked keeps its saved value."""
        m = self._get(mid)
        new = dict(config)
        for k in SECRET_KEYS:
            if new.get(k) in (None, "", MASK) and k in m["config"]:
                new[k] = m["config"][k]
        m["config"] = new
        self._save()

    def manager_list(self) -> list[dict[str, Any]]:
        """All modules for the manager screens, with secrets masked."""
        return [{**m, "config": masked(m["config"])} for m in self.all()]

    def all(self) -> list[dict[str, Any]]:
        return [{"id": k, **v} for k, v in self.state["modules"].items()]

    def visible_to(self, profile: Optional[str], is_manager: bool = False) -> list[dict[str, Any]]:
        """Modules a client should show. Manager sees all; others see enabled modules shared with them
        (or shared with everyone, i.e. an empty profile list)."""
        out = []
        for mid, m in self.state["modules"].items():
            if is_manager:
                out.append({"id": mid, **m, "config": masked(m["config"])})
            elif m["enabled"] and (not m["profiles"] or (profile and profile in m["profiles"])):
                out.append({"id": mid, **public_view(m)})
        return out

    def get_visible(self, mid: str, profile: Optional[str], is_manager: bool = False) -> Optional[dict[str, Any]]:
        """The full module record, but only if this caller may see it."""
        m = self.state["modules"].get(mid)
        if m is None:
            return None
        if is_manager or (m["enabled"] and (not m["profiles"] or (profile and profile in m["profiles"]))):
            return {"id": mid, **m}
        return None

    def _get(self, mid: str) -> dict[str, Any]:
        m = self.state["modules"].get(mid)
        if m is None:
            raise KeyError(f"no such module: {mid}")
        return m


# --------------------------------------------------------------------------- tiles
# Clients never talk to a module's own URLs: the agent fetches them (they may sit on the home LAN or
# carry an API key in the URL) and hands back just what a tile shows.
#
# config keys (all optional except the URL the kind needs):
#   url          JSON reading (weather/sensor/alarm/custom), page to open (link), or snapshot (camera)
#   snapshot_url camera still image (JPEG/PNG); falls back to url
#   fields       ["main.temp", {"key": "wind.speed", "label": "Wind", "unit": "m/s"}, ...]
#   state_key    alarm: where the armed/disarmed/triggered state is (default "state")
#   actions      [{"name": "Arm", "url": "...", "method": "POST", "body": {...}}, ...]
#   headers      extra HTTP headers for every request (e.g. an Authorization header)
#   homeassistant: url (http://homeassistant.local:8123), token (long-lived), entities ["light.kitchen", ...]


def public_view(m: dict[str, Any]) -> dict[str, Any]:
    """What a non-manager client gets: never the URLs, headers or other config secrets."""
    cfg = m.get("config", {})
    out: dict[str, Any] = {"name": m["name"], "kind": m["kind"],
                           "actions": [str(a.get("name", f"Action {i + 1}")) for i, a in enumerate(cfg.get("actions") or [])]}
    if m["kind"] == "link":
        out["link"] = str(cfg.get("url", ""))
    if m["kind"] == "homeassistant":
        out["actions"] = []  # per entity instead (POST /v1/modules/{id}/ha)
    return out


def _dig(data: Any, key: str) -> Any:
    for part in str(key).split("."):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def extract_values(data: Any, fields: Optional[list[Any]] = None, limit: int = 8) -> list[dict[str, Any]]:
    """Readings for a tile: the configured fields, or the first few plain values at the top level."""
    out: list[dict[str, Any]] = []
    if fields:
        for f in fields:
            spec = f if isinstance(f, dict) else {"key": str(f)}
            v = _dig(data, spec.get("key", ""))
            if isinstance(v, (str, int, float, bool)):
                out.append({"label": str(spec.get("label") or str(spec.get("key", "")).split(".")[-1]),
                            "value": v, "unit": str(spec.get("unit", ""))})
    elif isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, (str, int, float, bool)) and len(out) < limit:
                out.append({"label": str(k), "value": v, "unit": ""})
    return out[:limit]


def tile(m: dict[str, Any], data: Any) -> dict[str, Any]:
    """Assemble a tile from a fetched JSON reading."""
    cfg = m.get("config", {})
    t: dict[str, Any] = {"id": m["id"], "name": m["name"], "kind": m["kind"],
                         "values": extract_values(data, cfg.get("fields"))}
    if m["kind"] == "alarm":
        st = _dig(data, cfg.get("state_key", "state"))
        t["state"] = str(st) if st is not None else ""
    return t


# --------------------------------------------------------------------------- status helpers
KIND_WORDS = {"weather": "weather station", "camera": "camera", "alarm": "alarm", "sensor": "sensor",
              "link": "web link", "homeassistant": "Home Assistant", "custom": "custom module"}


def kind_label(kind: str) -> str:
    """A friendly name for a module kind, for a list row or picker."""
    return KIND_WORDS.get(str(kind), str(kind or "module"))


def module_line(m: dict[str, Any]) -> str:
    """One line for a registered module: name, kind and on / off state."""
    mod = m or {}
    state = "enabled" if mod.get("enabled") else "disabled"
    return f"{mod.get('name') or '?'} - {kind_label(mod.get('kind'))} - {state}"


def audience_word(profiles: list[str]) -> str:
    """Who can see a module: everyone, or a count of named profiles."""
    p = profiles or []
    if not p:
        return "everyone"
    return f"{len(p)} profile{'s' if len(p) != 1 else ''}"


def value_line(value: dict[str, Any]) -> str:
    """One line for a tile reading: label, value and unit."""
    v = value or {}
    val = v.get("value")
    line = f"{v.get('label') or 'reading'}: {'' if val is None else val}"
    unit = str(v.get("unit") or "")
    return line + (f" {unit}" if unit else "")


def modules_summary(modules: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for registered modules: total, enabled and per-kind counts."""
    rows = modules or []
    enabled = sum(1 for m in rows if m.get("enabled"))
    kinds: dict[str, int] = {}
    for m in rows:
        k = kind_label(m.get("kind"))
        kinds[k] = kinds.get(k, 0) + 1
    return {"total": len(rows), "enabled": enabled, "kinds": kinds,
            "text": f"{enabled} of {len(rows)} module{'s' if len(rows) != 1 else ''} enabled"}
