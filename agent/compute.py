"""Other machines that lend their power to the server (the gaming PC with the big GPU, say).

A node is any machine running an OpenAI-compatible server (Ollama, llama.cpp, LM Studio, vLLM). The owner adds it
here with its address, an optional Wake-on-LAN MAC, and switches. The server can then send heavy AI jobs to it,
wake it when it sleeps, and fall back to its own hardware when the node is off, disabled or unreachable. Nothing
runs on the node but what the owner already installed there; the node's API key is never sent back to a client.
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import jsonfile

MASK = "•••"
MAX_NODES = 8
FEATURES = {"ai_chat": "Ask the local AI (chat)", "assistant": "Home assistant answers (voice and text)", "tagging": "Photo tags (what is in a picture)",
            "stt": "Speech to text (voice memos, voice assistant)", "docs_chat": "Ask your documents (Paperless and notes)",
            "doc_summary": "Document summaries (each new Paperless document)",
            "memo_summary": "Recording summaries and action points (voice memos, the audioDB recorder)"}
# where / model a feature starts with before the owner changes it (it stays off until switched on)
FEATURE_DEFAULTS = {"docs_chat": {"where": "server", "model": "llama3.2:3b"}, "doc_summary": {"where": "auto", "model": "llama3.2:3b"},
                    "memo_summary": {"where": "auto", "model": "llama3.2:3b"}}
WHERE = ("auto", "pc", "server")  # auto: the big PC when it answers, else this server
ROLES = ("heavy", "light")  # heavy: big models (27B); light: small helper models that can also run on the server


def role_label(role: str) -> str:
    """A plain label for a node's role, for a settings row."""
    return "Big models (GPU PC)" if role == "heavy" else "Small helper models" if role == "light" else str(role or "unknown")


def where_label(where: str) -> str:
    """A plain label for where an AI feature runs."""
    return {"auto": "PC when on, else this server", "pc": "the big PC", "server": "this server"}.get(where, str(where or "unknown"))


def node_line(node: dict[str, Any]) -> str:
    """One-line summary of a node for a settings list: name, role, model and on/off."""
    state = "on" if node.get("enabled") else "off"
    bits = [role_label(node.get("role", "heavy")), state]
    if node.get("model"):
        bits.append(node["model"])
    return f"{node.get('name', '?')} ({'; '.join(bits)})"


def feature_line(name: str, f: dict[str, Any]) -> str:
    """One-line status of an AI feature: label, on/off and where it runs."""
    state = "on" if f.get("on") else "off"
    return f"{FEATURES.get(name, name)}: {state} - {where_label(f.get('where', 'auto'))}"


SERVICE_KEYS = ("ollama", "whisper", "immich_ml")


def _services(new: Any, old: dict[str, Any]) -> dict[str, str]:  # noqa: ANN401
    """Per-feature addresses of one machine, checked: {ollama|whisper|immich_ml: http://host:port}."""
    out = {k: str(v)[:200] for k, v in (old or {}).items() if k in SERVICE_KEYS and str(v).strip()}
    if isinstance(new, dict):
        for k, v in new.items():
            k, v = str(k), str(v or "").strip().rstrip("/")
            if k not in SERVICE_KEYS:
                continue
            if not v:
                out.pop(k, None)
                continue
            p = urllib.parse.urlparse(v)
            if p.scheme in ("http", "https") and p.hostname:
                out[k] = v[:200]
    return out


class Compute:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.state: dict[str, Any] = {"nodes": {}, "auto_wake": True, "features": {}}
        self.state.update(jsonfile.load(self.path, {}))

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=2)

    # ---- the list
    def nodes(self, secret: bool = False) -> dict[str, dict[str, Any]]:
        return {k: (v if secret else {**v, "api_key": MASK if v.get("api_key") else ""}) for k, v in self.state["nodes"].items()}

    def save(self, d: dict[str, Any]) -> dict[str, Any]:
        name = str(d.get("name", "")).strip()[:40]
        if not name:
            raise ValueError("give the machine a name")
        url = str(d.get("url", "")).strip().rstrip("/")
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            raise ValueError("the address must look like http://192.168.1.50:11434")
        mac = str(d.get("mac", "")).strip().lower().replace("-", ":")
        if mac and not re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
            raise ValueError("the MAC address must look like aa:bb:cc:dd:ee:ff")
        role = str(d.get("role", "heavy"))
        nid = re.sub(r"[^a-z0-9]+", "-", str(d.get("id") or name).lower()).strip("-")[:30] or "node"
        old = self.state["nodes"].get(nid, {})
        key = str(d.get("api_key", ""))
        if key == MASK:
            key = old.get("api_key", "")
        if nid not in self.state["nodes"] and len(self.state["nodes"]) >= MAX_NODES:
            raise ValueError("too many machines")
        node = {"name": name, "url": url, "api_key": key.strip()[:200], "model": str(d.get("model", "")).strip()[:100], "mac": mac,
                "broadcast": str(d.get("broadcast", "255.255.255.255")).strip()[:45] or "255.255.255.255",
                "role": role if role in ROLES else "heavy", "enabled": bool(d.get("enabled", True)),
                "wake": bool(d.get("wake", bool(mac))), "added": old.get("added", int(time.time())),
                # 2026-12-02: per-feature addresses for a machine that runs more than Ollama (e.g. the gaming PC's
                # whisper server on :8000 and Immich ML on :3003). `url` stays the Ollama address.
                "services": _services(d.get("services"), old.get("services") or {})}
        self.state["nodes"][nid] = node
        self._save()
        return {"id": nid, **self.nodes()[nid]}

    def remove(self, nid: str) -> bool:
        if self.state["nodes"].pop(nid, None) is None:
            return False
        self._save()
        return True

    def set_auto_wake(self, on: bool) -> None:
        self.state["auto_wake"] = bool(on)
        self._save()

    def summary(self) -> dict[str, Any]:
        """One overview card: how many machines / features are on, and what can do each job."""
        nodes = list(self.state["nodes"].values())
        features = self.state.get("features", {})
        by_role: dict[str, int] = {}
        for n in nodes:
            if n.get("enabled"):
                r = n.get("role", "heavy")
                by_role[r] = by_role.get(r, 0) + 1
        return {"nodes": len(nodes), "enabled": sum(1 for n in nodes if n.get("enabled")),
                "with_mac": sum(1 for n in nodes if n.get("mac")), "by_role": by_role,
                "auto_wake": bool(self.state.get("auto_wake", True)),
                "features_on": sum(1 for f in features.values() if f.get("on")),
                "features_total": len(FEATURES)}

    def can_do(self, feature: str) -> bool:
        """Is a feature switched on and able to run somewhere (a reachable node in auto/pc, or the server)?"""
        f = self.feature(feature)
        if not f.get("on"):
            return False
        where = f.get("where", "auto")
        if where == "server":
            return True
        return any(n.get("enabled") for n in self.state["nodes"].values())

    def enabled_ids(self) -> list[str]:
        """Ids of the machines currently enabled, in add order (for a status card)."""
        return [k for k, v in self.state["nodes"].items() if v.get("enabled")]

    def by_role(self, role: str) -> list[str]:
        """Ids of enabled machines of one role ('heavy' / 'light')."""
        return [k for k in self.enabled_ids() if self.state["nodes"][k].get("role", "heavy") == role]

    def wakeable_ids(self) -> list[str]:
        """Ids of enabled machines with a MAC address that can be woken by WoL."""
        return [k for k in self.enabled_ids() if self.state["nodes"][k].get("mac") and self.state["nodes"][k].get("wake")]

    def feature_lines(self) -> list[str]:
        """One line per AI feature for a settings screen."""
        return [feature_line(name, self.feature(name)) for name in FEATURES]

    def model_for(self, feature: str) -> str:
        """The model a feature will use: its own choice, else its node's model, else blank."""
        f = self.feature(feature)
        if f.get("model"):
            return str(f["model"])
        where = f.get("where", "auto")
        role = "light" if where == "server" else "heavy"
        for nid in self.by_role(role) or self.enabled_ids():
            m = self.state["nodes"][nid].get("model")
            if m:
                return str(m)
        return ""

    def status_lines(self) -> list[str]:
        """Plain-text overview for a watch / notification: enabled machines, features and wake."""
        out = [f"Machines: {len(self.enabled_ids())} on, {len(self.state['nodes'])} total"]
        if self.wakeable_ids():
            out.append(f"Wake-on-LAN: {len(self.wakeable_ids())} can wake")
        on = [name for name in FEATURES if self.feature(name).get("on")]
        out.append("AI features: " + (", ".join(FEATURES[n] for n in on) if on else "none on"))
        return out

    # ---- optional AI features (all off until the owner turns them on)
    def feature(self, name: str) -> dict[str, Any]:
        if name not in FEATURES:
            raise KeyError(name)
        return {"on": False, "where": "auto", "model": "", **FEATURE_DEFAULTS.get(name, {}), **self.state.setdefault("features", {}).get(name, {})}

    def features(self) -> dict[str, dict[str, Any]]:
        return {k: {**self.feature(k), "label": v} for k, v in FEATURES.items()}

    def set_feature(self, name: str, on: bool | None = None, where: str | None = None, model: str | None = None) -> dict[str, Any]:
        f = self.feature(name)
        if on is not None:
            f["on"] = bool(on)
        if where is not None:
            if where not in WHERE:
                raise ValueError("where must be auto, pc or server")
            f["where"] = where
        if model is not None:
            f["model"] = str(model).strip()[:100]
        self.state.setdefault("features", {})[name] = f
        self._save()
        return f

    # ---- talking to a node
    def _req(self, node: dict[str, Any], path: str, body: Any = None, timeout: float = 5) -> Any:  # noqa: ANN401
        headers = {"Content-Type": "application/json"}
        if node.get("api_key"):
            headers["Authorization"] = "Bearer " + node["api_key"]
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(node["url"] + path, data=data, headers=headers, method="POST" if data is not None else "GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the owner chose this address
            return json.loads(r.read(8 * 1024 * 1024) or b"null")

    def status(self, nid: str, timeout: float = 3) -> dict[str, Any]:
        node = self.state["nodes"][nid]
        t = time.time()
        try:
            models = [m.get("id", "") for m in (self._req(node, "/v1/models", timeout=timeout) or {}).get("data", [])]
        except (OSError, ValueError, urllib.error.URLError):
            return {"up": False, "models": []}
        return {"up": True, "models": models[:50], "ms": int((time.time() - t) * 1000)}

    def chat(self, nid: str, messages: list[dict[str, str]], model: str = "", max_tokens: int = 800, timeout: float = 300) -> str:
        node = self.state["nodes"][nid]
        out = self._req(node, "/v1/chat/completions", {"model": model or node.get("model", ""), "messages": messages,
                                                       "max_tokens": max(1, min(int(max_tokens), 8000)), "stream": False}, timeout)
        return str(out["choices"][0]["message"]["content"])

    def pick(self, role: str = "heavy", wait: float = 0, sleep=time.sleep) -> str | None:
        """The first enabled node of that role that answers; wakes a sleeping one (if allowed) and waits up to `wait` s.
        None means: use the server's own hardware."""
        cand = [k for k, v in self.state["nodes"].items() if v.get("enabled") and v.get("role") == role]
        for k in cand:
            if self.status(k)["up"]:
                return k
        if wait > 0 and self.state.get("auto_wake", True):
            woke = [k for k in cand if self.state["nodes"][k].get("wake") and self.state["nodes"][k].get("mac") and self.wake(k)]
            end = time.time() + wait
            while woke and time.time() < end:
                sleep(3)
                for k in woke:
                    if self.status(k)["up"]:
                        return k
        return None

    def wake(self, nid: str) -> bool:
        n = self.state["nodes"][nid]
        return bool(n.get("mac")) and send_magic(n["mac"], n.get("broadcast", "255.255.255.255"))


def send_magic(mac: str, broadcast: str = "255.255.255.255") -> bool:
    """Wake-on-LAN magic packet (UDP, port 9)."""
    raw = bytes.fromhex(mac.replace(":", ""))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.sendto(b"\xff" * 6 + raw * 16, (broadcast, 9))
        except OSError:
            return False
    return True
