"""Bridge to a locally running OpenCode V2 server (`opencode serve`, default http://127.0.0.1:4096).

Lets a paired phone (a) edit files inside one explicit workspace and (b) use OpenCode's model catalog
through its HTTP API. OpenCode is NOT bundled here and no model ships with this agent: it must be
installed and running separately. Experimental OpenCode endpoints (session wait, permission replies,
fs write) may change between versions; failures are reported, never silently ignored.

Explicit allowed-file-roots guarantee
-------------------------------------
Every client-supplied file path is workspace-RELATIVE. It is normalised (``\\`` -> ``/``), rejected if
absolute, drive-qualified, containing ``..`` or NUL, then resolved with ``Path.resolve()`` and required
to be inside the resolved workspace root via ``is_relative_to``. Symlinks that escape the workspace are
rejected by that resolve, and the check is repeated after any parent directory is created. No route in
this module can read or write a path outside that single workspace - this is the whole write surface.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import getpass
import json
import os
import platform
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import job_journal
import jsonfile
from server_app import app, auth
from server_config import CFG, CONFIG_PATH

# In this V2 tree the agent config module is server_config.py (there is no agent/config.py);
# CFG and CONFIG_PATH are imported from there, exactly as the other route modules do.
_OC_CFG = CFG.get("opencode") or {}
DEFAULT_URL = "http://127.0.0.1:4096"


def _valid_http_url(value: str) -> bool:
    parts = urllib.parse.urlsplit(value.strip())
    return parts.scheme in ("http", "https") and bool(parts.netloc) and not parts.username and not parts.password


_CONFIG_ERROR = ""
_RAW_URL = str(_OC_CFG.get("url") or DEFAULT_URL).strip()
if not _valid_http_url(_RAW_URL):  # only http/https, never file:// or a credential-bearing URL
    _RAW_URL = DEFAULT_URL
    _CONFIG_ERROR = "invalid opencode url in config (only http/https allowed); using default"

OC_URL = _RAW_URL.rstrip("/")
OC_KEY = str(_OC_CFG.get("api_key") or "")  # Bearer token, sent as a header, never echoed back
# Current OpenCode servers started with OPENCODE_SERVER_PASSWORD use HTTP Basic auth (user "opencode").
# Accept that as well as a Bearer api_key, and read the password from an env var by default so it is not
# duplicated in config. Either credential is scrubbed from every response.
OC_USER = str(_OC_CFG.get("username") or "opencode")
_PASSWORD_ENV = str(_OC_CFG.get("password_env") or "OPENCODE_SERVER_PASSWORD")
_PASSWORD_FILE = str(_OC_CFG.get("password_file") or "").strip()


def _refresh_auth() -> None:
    """Re-read the server password so a rotated OpenCode password needs no agent restart."""
    global OC_PASS, AUTH_MODE
    if _PASSWORD_FILE:
        try:
            OC_PASS = Path(_PASSWORD_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            OC_PASS = ""
    else:
        OC_PASS = str(_OC_CFG.get("password") or os.environ.get(_PASSWORD_ENV) or "")
    AUTH_MODE = "basic" if OC_PASS else ("bearer" if OC_KEY else "none")


_refresh_auth()
# Direct file routes are always workspace-scoped. OpenCode's own tools run in ITS configured location, which this
# bridge cannot change, so prompt-tool permissions are rejected unless the owner explicitly opts in.
PREFERRED_MODEL = str(_OC_CFG.get("preferred_model") or "").strip().lower()
# MI-06: the media-list importer has its own model so its automatic cloud fallback never borrows the
# owner's preferred coding model. Empty means the built-in free model (media_list_import.CLOUD_MODEL_FALLBACK).
MEDIA_IMPORT_MODEL = str(_OC_CFG.get("media_import_model") or "").strip().lower()
PERMISSION_REPLY = str(_OC_CFG.get("permission_reply") or "reject").strip().lower()
if PERMISSION_REPLY not in ("reject", "once", "always"):
    PERMISSION_REPLY = "reject"
if PERMISSION_REPLY == "reject":
    PERMISSION_NOTE = "prompt tool permissions are rejected; use Files to edit inside the workspace"
else:
    PERMISSION_NOTE = (f"prompt tool permissions set to '{PERMISSION_REPLY}' for this session "
                       "(OpenCode's own tools use its configured location, not this workspace)")
WORKSPACE = Path(str(_OC_CFG.get("workspace") or (CONFIG_PATH.parent / "opencode-workspace"))).expanduser()
try:
    OC_TIMEOUT = max(1.0, min(120.0, float(_OC_CFG.get("timeout") or 30)))
except (TypeError, ValueError):
    OC_TIMEOUT = 30.0

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

MAX_RESPONSE = 8 * 1024 * 1024
MAX_FILE = 512 * 1024
MAX_TEXT = 200 * 1024
MAX_PROMPT = 8000
MAX_JOBS = 20
JOB_TTL = 30 * 60
MAX_JOB_SECONDS = 15 * 60
FREE_RULE = ("OpenCode catalog: provider opencode/opencode-go or zero input price; "
             "local Ollama models are free to use here too")

# Conversations you have had in OpenCode live in its local SQLite database. Importing them means both the
# agent (this JSON store) and the phone (which fetches it and saves into AiChats) can see those transcripts.
OC_DB = Path.home() / ".local/share/opencode/opencode.db"
IMPORTED_CHATS = CONFIG_PATH.parent / "opencode-imported-chats.json"

_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}

# A restart of this agent must not lose the job the phone is polling. OpenCode runs as its own service and
# keeps working; resume_jobs() at the bottom of this module reattaches to these saved sessions.
for _jid, _saved in job_journal.load("oc").items():
    _JOBS[_jid] = _saved


# --------------------------------------------------------------------------- small helpers
def _scrub(value: Any) -> str:
    """Short, single-line error text. Never let the configured API key into a response."""
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ")
    for secret in (OC_KEY, OC_PASS):
        if secret:
            text = text.replace(secret, "***")
    return text.strip()[:240]


def _short(exc: Exception) -> str:
    return _scrub(str(exc) or type(exc).__name__)


def _price(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_list(data: Any, *keys: str) -> list[Any]:
    """OpenCode's list shapes vary: a bare list, or one under `models` / `data` / `items`."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


_SENSITIVE = ("key", "token", "secret", "password", "passwd", "credential", "authorization")


def _sanitize(obj: Any, depth: int = 0) -> Any:
    """Keep server info useful but drop auth material and deep/bulky structures."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            name = str(k)[:80]
            if any(w in name.lower() for w in _SENSITIVE):
                continue
            if isinstance(v, (dict, list)):
                if depth < 2:
                    out[name] = _sanitize(v, depth + 1)
            elif isinstance(v, str):
                out[name] = v[:200]
            elif isinstance(v, (int, float, bool)) or v is None:
                out[name] = v
        return out
    if isinstance(obj, list):
        out_list: list[Any] = []
        for item in obj[:20]:
            if isinstance(item, (dict, list)):
                out_list.append(_sanitize(item, depth + 1))
            elif isinstance(item, str):
                out_list.append(item[:200])
            elif isinstance(item, (int, float, bool)) or item is None:
                out_list.append(item)
        return out_list
    return obj[:200] if isinstance(obj, str) else obj


def _auth_headers(accept: str = "application/json") -> dict[str, str]:
    """Headers for any OpenCode call, including the SSE event stream. Secrets are never returned to a client."""
    _refresh_auth()
    headers = {"Accept": accept}
    if OC_PASS:
        basic = base64.b64encode(f"{OC_USER}:{OC_PASS}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = "Basic " + basic
    elif OC_KEY:
        headers["Authorization"] = "Bearer " + OC_KEY
    return headers


def _oc(method: str, path: str, body: Any = None, timeout: float | None = None) -> Any:
    """One JSON call to OpenCode. Raises HTTPException(502) with a short, key-free error string."""
    url = OC_URL + (path if path.startswith("/") else "/" + path)
    headers = _auth_headers()
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout if timeout is not None else OC_TIMEOUT) as resp:
            raw = resp.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as e:
        raise HTTPException(502, f"opencode {method} {path}: HTTP {e.code} {_scrub(e.reason)}") from None
    except urllib.error.URLError as e:
        raise HTTPException(502, f"opencode unreachable: {_scrub(e.reason or e)}") from None
    except (TimeoutError, OSError) as e:
        raise HTTPException(502, f"opencode {method} failed: {_short(e)}") from None
    if len(raw) > MAX_RESPONSE:
        raise HTTPException(502, "opencode response too large")
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, UnicodeError):
        raise HTTPException(502, "opencode returned invalid JSON") from None


def _owner(request: Request) -> None:
    """Owner-only gate, same rule as the library's `_owner_item`: a profile session may read, not change."""
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can change OpenCode files or start jobs")


def _workspace() -> Path:
    ws = WORKSPACE.resolve()
    ws.mkdir(parents=True, exist_ok=True)  # created on first use
    return ws


def _safe_path(raw: Any, *, make_parents: bool = False, allow_root: bool = False) -> tuple[Path, str]:
    """Resolve a workspace-relative path and prove it stays inside the allowed workspace."""
    rel = str(raw or "").replace("\\", "/").strip()
    if rel == "" and allow_root:
        ws = _workspace()
        return ws, ""
    if (not rel or len(rel) > 1024 or "\x00" in rel or ":" in rel or rel.startswith("/")
            or any(part in ("..", "") for part in rel.split("/"))):
        raise HTTPException(400, "path must be workspace-relative (no absolute paths, drives or '..')")
    ws = _workspace()
    candidate = (ws / rel).resolve()
    if not candidate.is_relative_to(ws):  # also catches symlinks escaping the workspace
        raise HTTPException(400, "path escapes the allowed workspace")
    if make_parents:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate = candidate.resolve()  # re-check: a parent may have been replaced by a symlink
        if not candidate.is_relative_to(ws):
            raise HTTPException(400, "path escapes the allowed workspace")
    return candidate, candidate.relative_to(ws).as_posix()


# --------------------------------------------------------------------------- status / models
@app.get("/v1/opencode/status", dependencies=[Depends(auth)])
async def opencode_status() -> Any:  # noqa: ANN401
    _refresh_auth()
    info: dict[str, Any] = {}
    error = _CONFIG_ERROR
    reachable = False
    try:
        data = await asyncio.to_thread(_oc, "GET", "/api/info", None, 2.0)  # never block > 3 s
        if isinstance(data, dict):
            info = _sanitize(data)
            reachable = True
        else:
            error = error or "OpenCode /api/info returned an unexpected shape"
    except HTTPException as e:
        error = error or _scrub(e.detail)
    except Exception as e:  # noqa: BLE001
        error = error or _short(e)
    return {"configured_url": OC_URL, "reachable": reachable, "auth": AUTH_MODE, "info": info,
            "workspace": str(WORKSPACE.resolve()), "error": error}


@app.post("/v1/opencode/keep-alive", dependencies=[Depends(auth)])
async def opencode_keep_alive(request: Request) -> Any:  # noqa: ANN401
    """Report whether the OpenCode API server is still up; it runs independently of the phone app."""
    _owner(request)
    host = urllib.parse.urlsplit(OC_URL).hostname
    if host not in LOCAL_HOSTS:
        return {"ok": False, "reachable": False, "action": "remote",
                "message": "OpenCode is configured on a remote host; check it on that machine.",
                "error": f"configured host {host} is not local"}
    try:
        info = await asyncio.to_thread(_oc, "GET", "/api/info", None, 2.0)
        if isinstance(info, dict):
            return {"ok": True, "reachable": True, "action": "already-running", "url": OC_URL,
                    "message": "OpenCode is running on the server and stays up after the app closes."}
        error = "OpenCode /api/info returned an unexpected shape"
    except HTTPException as e:
        error = _scrub(e.detail)
    except Exception as e:  # noqa: BLE001
        error = _short(e)
    return {"ok": False, "reachable": False, "action": "unreachable", "url": OC_URL,
            "message": "OpenCode is not reachable. Restart the OpenCode server on the host.",
            "error": error}


def _opencode_unit() -> str:
    """The fixed user systemd unit that owns this bridge's port. No caller-supplied unit names."""
    configured = str(_OC_CFG.get("service") or "").strip()
    if configured:
        unit = configured
    else:
        port = urllib.parse.urlsplit(OC_URL).port or 4096
        unit = f"opencode-{port}.service"
    if not re.fullmatch(r"[A-Za-z0-9_.@:-]+\.service", unit) or "/" in unit:
        raise HTTPException(400, "invalid OpenCode service name in config")
    return unit


def _user_systemctl(*args: str) -> subprocess.CompletedProcess[str]:
    """Run one bounded user-level systemctl command as the agent's own user. Never shell, never sudo."""
    env = os.environ.copy()
    uid = os.getuid()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    return subprocess.run(["systemctl", "--user", *args], env=env, capture_output=True,
                          text=True, timeout=20, check=False)  # noqa: S603 - fixed argv, no shell


@app.post("/v1/opencode/start", dependencies=[Depends(auth)])
async def opencode_start(request: Request) -> Any:  # noqa: ANN401
    """Owner button: make `opencode serve --hostname 0.0.0.0` permanent, then open a session in it.

    The systemd user unit is enabled (starts at boot, restarts if it dies) and started here. Nothing in the
    request can choose a command, port, unit, path or credential. A session is created in the running server so
    the phone can keep working after the app, window or shell is closed.
    """
    _owner(request)
    _refresh_auth()
    host = urllib.parse.urlsplit(OC_URL).hostname
    if host not in LOCAL_HOSTS:
        raise HTTPException(400, "the persistent OpenCode server can only be started on this machine")
    if not OC_PASS:
        raise HTTPException(400, "set the OpenCode password (opencode.password_file) before exposing it on 0.0.0.0")
    unit = _opencode_unit()

    was_up = False
    try:
        was_up = isinstance(await asyncio.to_thread(_oc, "GET", "/api/info", None, 2.0), dict)
    except HTTPException:
        pass

    try:
        result = await asyncio.to_thread(_user_systemctl, "enable", "--now", unit)
    except subprocess.TimeoutExpired:
        raise HTTPException(502, "starting OpenCode timed out") from None
    except OSError as e:
        raise HTTPException(502, _short(e)) from None
    if result.returncode != 0:
        detail = _scrub((result.stderr or result.stdout or "").strip())[:300]
        raise HTTPException(502, f"could not start {unit}: {detail or 'systemd refused the request'}")

    reachable = False
    error = ""
    for _ in range(10):
        try:
            reachable = isinstance(await asyncio.to_thread(_oc, "GET", "/api/info", None, 2.0), dict)
        except HTTPException as e:
            error = _scrub(e.detail)
        if reachable:
            break
        await asyncio.sleep(0.7)
    if not reachable:
        raise HTTPException(502, f"{unit} started but OpenCode is not answering on {OC_URL}: {error}")

    sid = ""
    session_error = ""
    try:
        created = await asyncio.to_thread(_create_session, "", "")
        sid = str(created or "")
    except Exception as e:  # noqa: BLE001 - the server is up; a session failure must not hide that
        session_error = _scrub(e.detail if isinstance(e, HTTPException) else e)[:200]
    return {"ok": True, "reachable": True, "action": "already-running" if was_up else "started",
            "unit": unit, "host": "0.0.0.0", "url": OC_URL, "session": sid,
            "message": ("OpenCode is running in the background (starts at boot, survives this app and closed windows)."
                        + (f" Session {sid[:8]} is ready." if sid else "")
                        + (f" Session note: {session_error}" if session_error else ""))}


def _model_items(data: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for m in _as_list(data, "models", "data", "items"):
        if not isinstance(m, dict):
            continue
        # OpenCode V2 /api/model uses `providerID` and a LIST of cost tiers, not `provider` / a single dict.
        provider = m.get("providerID") or m.get("provider")
        if isinstance(provider, dict):
            pid = str(provider.get("id") or provider.get("name") or "")
        else:
            pid = str(provider or "")
        if not pid and isinstance(m.get("settings"), dict):
            pid = str(m["settings"].get("provider") or "")
        mid = str(m.get("id") or m.get("modelID") or m.get("model") or m.get("name") or "")
        if not mid:
            continue
        cost = m.get("cost")
        if isinstance(cost, list) and cost and isinstance(cost[0], dict):
            cost = cost[0]
        if not isinstance(cost, dict):
            cost = {}
        input_price = _price(cost.get("input", m.get("input", m.get("input_cost"))))
        output_price = _price(cost.get("output", m.get("output", m.get("output_cost"))))
        context = m.get("context", m.get("context_window"))
        if context is None and isinstance(m.get("limit"), dict):
            context = m["limit"].get("context")
        free_providers = ("opencode", "opencode-go", "ollama")
        items.append({"id": mid, "provider": pid, "name": str(m.get("name") or mid),
                      "free": bool(pid.lower() in free_providers or input_price == 0.0),
                      "input": input_price, "output": output_price, "context": _price(context)})
    # The phone picks the first FREE model, so put the configured working default first within that group.
    items.sort(key=lambda x: (not x["free"], x["id"].strip().lower() != PREFERRED_MODEL,
                              x["provider"], x["id"]))
    return items


@app.get("/v1/opencode/models", dependencies=[Depends(auth)])
async def opencode_models() -> Any:  # noqa: ANN401
    error = _CONFIG_ERROR
    items: list[dict[str, Any]] = []
    try:
        data = await asyncio.to_thread(_oc, "GET", "/api/model")
        items = _model_items(data)
        if not items:
            error = error or "OpenCode /api/model returned no models"
    except HTTPException as e:
        error = error or _scrub(e.detail)
    except Exception as e:  # noqa: BLE001
        error = error or _short(e)
    return {"items": items, "free_rule": FREE_RULE, "count": len(items), "error": error}


def _live_events(sid: str, state: dict[str, Any], finished: threading.Event, stop: Any = None) -> None:
    """Follow OpenCode's /api/event stream for one session and collect text/reasoning deltas as they are written.

    `/api/session/{id}/message` only shows an assistant message once it is complete, so polling alone made a long
    answer appear all at once at the end. `/api/event` carries `session.text.delta` / `session.reasoning.delta`
    while it is still streaming. A failed listener is harmless: the poll loop still shows the finished message.
    """
    try:
        req = urllib.request.Request(OC_URL + "/api/event", headers=_auth_headers("text/event-stream"))
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - the owner chose this OpenCode address
            while not finished.is_set() and (stop is None or not stop.is_set()):
                raw = r.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    event = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if not isinstance(event, dict) or not str(event.get("type") or "").startswith("session."):
                    continue
                data = event.get("data")
                if not isinstance(data, dict) or str(data.get("sessionID") or "") != sid:
                    continue
                delta = data.get("delta")
                if not isinstance(delta, str) or not delta:
                    continue
                if event["type"] == "session.text.delta":
                    state["text"] += delta
                elif event["type"] == "session.reasoning.delta":
                    state["reasoning"] += delta
    except Exception as e:  # noqa: BLE001 - live text is a bonus, the poll loop is the source of truth
        state["error"] = _short(e)


def _merge_live_thought(act: dict[str, Any], live_text: str, model: str) -> None:
    """Keep the phone's first Thought card live before /message exposes the ordered parts.

    Once real reasoning parts appear they win, so the same thought is never shown twice. If the event stream is
    ahead of the part view (it usually is), only extend a real thought whose text is a prefix of the live text.
    """
    acts = act.setdefault("activity", [])
    acts[:] = [a for a in acts if a.get("id") != "live"]
    if not live_text:
        return
    real = [a for a in acts if a.get("kind") == "thought"]
    if real:
        last = real[-1]
        seen = str(last.get("text") or "")
        if live_text.startswith(seen) and len(live_text) > len(seen):
            last["text"] = live_text
        return
    acts.insert(0, {"kind": "thought", "id": "live", "text": live_text, "model": model, "live": True})


def cloud_chat(messages: list[dict[str, Any]], model: str, timeout: float = 300.0,
               progress: Any = None, stop: Any = None, live_events: bool = True) -> dict[str, Any]:
    """Use one of OpenCode's free cloud models for a plain chat turn.

    The local-AI chat sends the whole conversation on every request (there is no server-side chat state),
    so we send that transcript as one prompt to a fresh OpenCode session. This keeps the free cloud models
    available from the same chat UI without changing the local-only storage model on the phone.
    """
    lines: list[str] = []
    system = [m for m in messages if isinstance(m, dict) and m.get("role") == "system"]
    rest = [m for m in messages if not (isinstance(m, dict) and m.get("role") == "system")]
    for m in system + rest[-20:]:  # instructions always survive; only the oldest turns are dropped
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").lower()
        c = m.get("content", "")
        if isinstance(c, list):  # the phone's multimodal parts: keep the text pieces only
            c = "\n".join(str(p.get("text") or "") for p in c if isinstance(p, dict) and p.get("text"))
        text = str(c or "").strip()
        if text:
            lines.append(f"{role}: {text}")
    prompt = "\n\n".join(lines)[:40000]
    if not prompt:
        raise ValueError("empty chat message")
    provider_id, model_name = _resolve_model(model)
    prompt_thread = None
    prompt_problems: list[str] = []
    if progress is not None:
        sid, prompt_thread, prompt_problems = _prompt_async(prompt, provider_id, model_name)
    else:
        sid = _create_and_prompt(prompt, provider_id, model_name)
    quoted = urllib.parse.quote(sid, safe="")
    t0 = time.time()
    act: dict[str, Any] = {"text": "", "reasoning": "", "steps": [], "done": False}
    child_state: dict[str, Any] = {}
    error = ""
    live: dict[str, str] = {"text": "", "reasoning": "", "error": ""}
    live_stop = threading.Event()
    if progress is not None and live_events:
        threading.Thread(target=_live_events, args=(sid, live, live_stop, stop),
                         name=f"oc-live-{sid[:8]}", daemon=True).start()
    # Poll until OpenCode marks the session idle. The old loop returned on the FIRST text it saw, so an answer
    # that was still streaming (or an agent still running tools) came back cut short. A stream gets twice as long:
    # the owner can already read the answer as it arrives, and a slow subagent must not cut the text off.
    hard_timeout = timeout * 2 if progress is not None else timeout
    # OC-01: a quiet turn used to issue 2-6 synchronous requests every 0.8 s for up to an hour. Permissions and
    # child sessions are checked on their own slower ticks, and an unchanged view backs off instead of spinning.
    last_permission = 0.0
    last_sig: tuple[Any, ...] | None = None
    quiet = 0
    try:
        while time.time() - t0 < hard_timeout:
            if stop is not None and stop.is_set():
                with contextlib.suppress(HTTPException):
                    _oc("POST", f"/api/session/{quoted}/interrupt", {})
                break
            now = time.time()
            if now - last_permission >= 5.0:
                _approve_permissions(sid)  # tool permissions are rare; 0.8 s checks were pure overhead
                last_permission = now
            if prompt_problems and not act["text"]:
                error = prompt_problems[0]
                break
            try:
                data = _oc("GET", f"/api/session/{quoted}/message")
                act = session_activity(data)
                error = _extract_error(data)
            except HTTPException as e:  # noqa: PERF203 - keep polling; the session may not be ready yet
                error = _scrub(e.detail)
                data = None
            # /message can say "idle" while its assistant content is still empty; prefer whichever view is longer.
            # Once the finished message appears it is complete, so it wins over a possibly truncated delta stream.
            if len(live["text"]) > len(act.get("text") or ""):
                act["text"] = live["text"]
            if len(live["reasoning"]) > len(act.get("reasoning") or ""):
                act["reasoning"] = live["reasoning"]
            _merge_live_thought(act, live["reasoning"], model_name)
            children_busy = _follow_subagents(act["steps"], child_state)
            if children_busy:
                child_state["last_busy"] = time.time()
            # A finished background subagent hands its result back to the parent (a "synthetic" message), which then
            # answers again. Wait for every hand-back; 45 s after the last busy child is the safety net.
            background = sum(1 for st in act["steps"] if st.get("session"))
            settling = act.get("returns", 0) < background and time.time() - child_state.get("last_busy", t0) < 45
            if progress is not None:
                progress(act)
            if (act["done"] and not children_busy and not settling) or (error and data is not None):
                break
            # Adaptive cadence: full speed while tools/subagents are working; back off progressively when the
            # view has not changed, instead of repeating the same requests 1.25 times per second.
            sig = (len(act.get("text") or ""), len(act.get("reasoning") or ""),
                   tuple((str(s.get("kind") or ""), str(s.get("status") or ""), str(s.get("session") or ""))
                         for s in act["steps"]),
                   len(act.get("activity") or []), bool(act.get("done")), bool(error))
            if sig == last_sig:
                quiet += 1
            else:
                quiet = 0
                last_sig = sig
            if children_busy or settling or error:
                delay = 0.8
            elif quiet >= 3:
                delay = 4.0
            elif quiet >= 2:
                delay = 3.0
            elif quiet >= 1:
                delay = 1.6
            else:
                delay = 1.2
            time.sleep(delay)
    finally:
        live_stop.set()
    text = act["text"].strip()
    if len(live["text"]) > len(text):
        text = live["text"].strip()  # a stopped answer may never appear in /message, but its deltas were seen
    if prompt_thread is not None:
        prompt_thread.join(timeout=2.0)  # only to collect a late startup error; never delays the answer
        if prompt_problems and not text:
            error = error or prompt_problems[0]
    if not text and not error and not (stop is not None and stop.is_set()):
        error = f"the model did not answer within {int(hard_timeout)}s"
    # No fake "stopped waiting" note on a real answer: with streaming the owner already saw every token, and a
    # slow subagent shouldn't make the finished answer look broken.
    reasoning = act["reasoning"]
    if len(live["reasoning"]) > len(reasoning):
        reasoning = live["reasoning"]
    return {"text": text, "error": error, "session": sid, "model": model_name, "reasoning": reasoning,
            "steps": act["steps"], "activity": act.get("activity") or [],
            "images": act.get("images") or [], "files": act.get("files") or [],
            "attachments": act.get("attachments") or [],
            "provider": provider_id or "opencode", "where": "OpenCode cloud (free)",
            "ms": int((time.time() - t0) * 1000)}


SUBAGENT_TOOLS = ("task", "agent", "subagent", "delegate")

# Item #8: pictures/files an assistant turn produced are passed to the phone as small, renderable rows.
_ATTACHMENT_MAX = 20
_INLINE_MAX = 900 * 1024


def _attachment_row(src: dict[str, Any], ix: int, bucket: str) -> dict[str, Any]:
    """One renderable row. Only explicit attachment fields are used; tool outputs and file text are never copied."""
    source = src.get("source") if isinstance(src.get("source"), dict) else {}
    state = src.get("state") if isinstance(src.get("state"), dict) else {}
    meta = src.get("metadata") if isinstance(src.get("metadata"), dict) else {}
    def first(*keys: str) -> Any:
        for obj in (src, source, state, meta):
            for key in keys:
                val = obj.get(key)
                if val not in (None, "", {}, []):
                    return val
        return ""
    name = str(first("name", "filename", "title", "file_name") or "")[:180]
    mime = str(first("mime", "mime_type", "media_type", "content_type") or "")[:100]
    if not name and bucket == "images":
        name = f"Photo {ix + 1}"
    if not name:
        name = f"chat-{bucket[:-1]}-{ix + 1}"
    size = _price(first("size", "bytes", "byte_count")) or 0
    row: dict[str, Any] = {"name": name, "size": max(0, int(size)), "mime": mime}
    aid = str(first("aid", "attachment_id", "file_id") or "")[:64]
    path = str(first("path", "download", "url") or "")[:300]
    data = first("data", "base64", "image_data")
    if aid:
        row["aid"] = aid
    if path:
        row["path"] = path
    if data:
        row["data"] = str(data)[:_INLINE_MAX]
    return row


def _attachment_rows(part: dict[str, Any], ix: int) -> list[tuple[str, dict[str, Any]]]:
    """Rows from an assistant part, in the order the model produced them."""
    out: list[tuple[str, dict[str, Any]]] = []
    for field in ("images", "files", "attachments"):
        for j, val in enumerate(_as_list(part, field)):
            if isinstance(val, dict):
                out.append((field, _attachment_row(val, j, field)))
            elif field == "images" and isinstance(val, str) and val.strip():
                out.append(("images", {"name": f"Photo {j + 1}", "size": 0, "mime": "image/jpeg",
                                       "data": val.strip()[:_INLINE_MAX]}))
    kind = str(part.get("type") or "").lower()
    if kind in ("image", "file", "attachment"):
        bucket = "images" if kind == "image" or str(part.get("mime") or "").startswith("image/") else (
            "attachments" if kind == "attachment" else "files")
        out.append((bucket, _attachment_row(part, ix, bucket)))
    return out


def _follow_subagents(steps: list[dict[str, Any]], state: dict[str, Any]) -> bool:
    """Look inside each background subagent's own session: mark the step running/completed and show the tool it is
    using right now. True while any of them is still working. At most 4 children are polled per round, at most once
    per second (OC-01: the parent loop can still run at 0.8 s without multiplying child requests)."""
    now = time.time()
    # The parent's steps are read afresh every round: what was seen in each child is kept here and put on them again.
    seen: dict[str, dict[str, Any]] = state.setdefault("seen", {})
    children = [s for s in steps if s.get("session")]
    for step in children:
        step.update(seen.get(step["session"], {}))
    if state.get("last_poll") and now - float(state["last_poll"]) < 1.0:
        return bool(state.get("busy"))
    state["last_poll"] = now
    busy = False
    for step in children[-4:]:
        quoted = urllib.parse.quote(step["session"], safe="")
        try:
            child = session_activity(_oc("GET", f"/api/session/{quoted}/message"))
        except HTTPException:
            continue
        live = [c for c in child["steps"] if c["status"] in ("pending", "running")]
        busy = busy or not child["done"]
        found = {"status": "completed" if child["done"] else "running", "tools": len(child["steps"])}
        if live:
            found["now"] = (live[-1]["name"] + (" " + live[-1]["title"] if live[-1]["title"] else ""))[:120]
        step.update(found)
        seen[step["session"]] = found
    state["busy"] = busy
    return busy


def session_activity(data: Any) -> dict[str, Any]:
    """Everything the phone shows while an OpenCode answer is being made.

    {text, reasoning, done, steps:[{kind: tool|subagent, name, title, status}]}. `done` is OpenCode's own
    `idle` marker (or a finished assistant turn with no tool still running). Subagents are the `task`-style
    tools: their title is the description the model gave the helper."""
    texts: list[str] = []
    thoughts: list[str] = []
    steps: list[dict[str, Any]] = []
    parts_out: dict[str, list[dict[str, Any]]] = {"images": [], "files": [], "attachments": []}
    seen_rows: set[tuple[Any, ...]] = set()
    # The phone shows each part as its own message, in the order OpenCode wrote it: thought, tool, thought, tool…
    # `steps` stays for older clients; activity shares the same step dicts so subagent updates reach both views.
    activity: list[dict[str, Any]] = []
    done = False
    last_finished = False
    msgs = [m for m in _as_list(data, "messages", "data", "items") if isinstance(m, dict)]
    msgs.sort(key=lambda m: (m.get("time") or {}).get("created") or 0)  # V2 lists newest first
    seen_answer = False
    returns = 0
    for m in msgs:
        kind = str(m.get("type") or (m.get("info") or {}).get("role") or "")
        if kind == "idle":
            done = seen_answer  # an idle marker only counts after this prompt's answer began
            continue
        if kind == "synthetic":  # a background subagent's result handed back to this session
            returns += 1
            done = False
            continue
        if kind not in ("assistant", ""):
            continue
        seen_answer = True
        done = False  # newer activity after an idle marker: still working
        info = m.get("info") if isinstance(m.get("info"), dict) else {}
        mid = str(m.get("id") or info.get("id") or "")
        model_info = m.get("model") if isinstance(m.get("model"), dict) else info.get("model")
        model_name = str(model_info.get("id") or "") if isinstance(model_info, dict) else str(model_info or "")
        tok = m.get("tokens") if isinstance(m.get("tokens"), dict) else info.get("tokens")
        tokens = 0
        if isinstance(tok, dict):
            tokens = sum(int(tok.get(k) or 0) for k in ("input", "output", "reasoning"))
            cache = tok.get("cache") if isinstance(tok.get("cache"), dict) else {}
            tokens += sum(int(cache.get(k) or 0) for k in ("read", "write"))
        content = m.get("parts", m.get("content"))
        for ix, p in enumerate(content if isinstance(content, list) else []):
            if not isinstance(p, dict):
                continue
            t = str(p.get("type") or "")
            for bucket, row in _attachment_rows(p, ix):
                key = (bucket, row.get("name"), row.get("aid"), row.get("path"), str(row.get("data"))[:64])
                if key in seen_rows or len(parts_out[bucket]) >= _ATTACHMENT_MAX:
                    continue
                seen_rows.add(key)
                parts_out[bucket].append(row)
            if t in ("text", "output") and p.get("text"):
                texts.append(str(p["text"]))
            elif t == "reasoning" and p.get("text"):
                part_id = str(p.get("id") or f"{mid}:{ix}")
                thoughts.append(str(p["text"]))
                activity.append({"kind": "thought", "id": part_id, "text": str(p["text"]),
                                 "model": model_name, "tokens": tokens})
            elif t == "tool":
                name = str(p.get("name") or p.get("tool") or "tool")
                st = p.get("state") if isinstance(p.get("state"), dict) else {}
                inp = st.get("input") if isinstance(st.get("input"), dict) else {}
                title = (inp.get("description") or inp.get("query") or inp.get("filePath") or inp.get("path")
                         or inp.get("url") or inp.get("pattern") or inp.get("command") or inp.get("prompt") or "")
                sub = name.lower() in SUBAGENT_TOOLS
                meta = st.get("metadata") if isinstance(st.get("metadata"), dict) else {}
                step = {"kind": "subagent" if sub else "tool",
                        "name": str(inp.get("subagent_type") or inp.get("agent") or name) if sub else name,
                        "title": _scrub(str(title))[:140],
                        "status": str(st.get("status") or "running")}
                # what the phone shows when a step is tapped: the exact input and the start of the tool's output
                detail = inp.get("command") or inp.get("query") or inp.get("url") or inp.get("pattern") or inp.get("prompt")
                if detail and str(detail) != str(title):
                    step["input"] = _scrub(str(detail))[:400]
                outs = st.get("content") if isinstance(st.get("content"), list) else []
                out = "\n".join(str(c.get("text") or "") for c in outs if isinstance(c, dict))
                if not out and isinstance(st.get("output"), str):
                    out = st["output"]
                if out:
                    step["out"] = _scrub(out.strip())[:600]
                if st.get("error"):
                    step["out"] = _scrub(str(st.get("error")))[:400]
                    step["status"] = "error"
                if sub and meta.get("sessionID"):  # a background subagent: its own session does the work
                    step["session"] = str(meta["sessionID"])
                    if str(meta.get("status") or "") == "running":
                        step["status"] = "running"
                step.update({"id": str(p.get("id") or f"{mid}:{ix}"), "model": model_name, "tokens": tokens})
                steps.append(step)
                activity.append(step)  # same object: _follow_subagents updates it in place
        fin = m.get("finish") or (m.get("time") or {}).get("completed")
        last_finished = bool(fin) and str(m.get("finish") or "stop") not in ("tool-calls", "tool_calls")
    running = any(s["status"] in ("pending", "running") for s in steps)
    return {"text": "\n".join(texts), "reasoning": "\n\n".join(thoughts)[-20000:], "steps": steps[-60:],
            "activity": activity[-80:],
            "images": parts_out["images"], "files": parts_out["files"], "attachments": parts_out["attachments"],
            "done": done or (last_finished and not running and bool(texts)), "returns": returns}


# --------------------------------------------------------------------------- files
def _list_via_opencode(p: Path, rel: str) -> list[dict[str, Any]]:
    data = _oc("GET", "/api/fs/list?" + urllib.parse.urlencode({"path": str(p)}))
    if not isinstance(data, (list, dict)):
        raise ValueError("unexpected /api/fs/list shape")
    out: list[dict[str, Any]] = []
    for e in _as_list(data, "entries", "items", "files"):
        if not isinstance(e, dict):
            continue
        name = str(e.get("name") or "").strip("/")
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            continue
        try:
            _, child_rel = _safe_path(f"{rel}/{name}" if rel else name)
        except HTTPException:
            continue
        is_dir = bool(e.get("dir") or e.get("isDirectory") or e.get("is_dir")
                      or str(e.get("type") or "").lower() in ("dir", "directory"))
        size = _price(e.get("size"))
        out.append({"name": name, "path": child_rel, "dir": is_dir, "size": int(size) if size else 0})
    return out


def _list_local(p: Path, rel: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with os.scandir(p) as it:
        for ent in it:
            try:
                _, child_rel = _safe_path(f"{rel}/{ent.name}" if rel else ent.name)
                is_dir = ent.is_dir(follow_symlinks=False)
                size = 0 if is_dir else ent.stat(follow_symlinks=False).st_size
            except (HTTPException, OSError):  # symlink escaping the workspace, or a vanished entry
                continue
            out.append({"name": ent.name, "path": child_rel, "dir": is_dir, "size": int(size)})
    return out


@app.get("/v1/opencode/files", dependencies=[Depends(auth)])
async def opencode_files(path: str = "") -> Any:  # noqa: ANN401
    p, rel = _safe_path(path, allow_root=True)
    error = ""
    source = "opencode"
    try:
        entries = await asyncio.to_thread(_list_via_opencode, p, rel)
    except Exception as e:  # noqa: BLE001 - OpenCode's fs route is optional / version dependent
        error = _short(e)
        try:
            entries = await asyncio.to_thread(_list_local, p, rel)
        except Exception as e2:  # noqa: BLE001
            return {"path": rel, "entries": [], "source": "local", "error": error + "; local: " + _short(e2)}
        source = "local"
    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return {"path": rel, "entries": entries, "source": source, "error": error}


def _read_local(p: Path) -> tuple[str, str]:
    # Deliberately local: the workspace is on this same machine and OpenCode's /api/fs/read/* response
    # shape varies by version. This route never contacts OpenCode.
    try:
        if not p.exists():
            return "", "no such file"
        if p.is_dir():
            return "", "path is a directory"
        size = p.stat().st_size
        with p.open("r", encoding="utf-8", errors="replace") as f:
            content = f.read(MAX_FILE)
        return content, ("file larger than 512 KB; content truncated" if size > MAX_FILE else "")
    except OSError as e:
        return "", _short(e)


@app.get("/v1/opencode/file", dependencies=[Depends(auth)])
async def opencode_file_get(path: str = "") -> Any:  # noqa: ANN401
    p, rel = _safe_path(path)
    content, error = await asyncio.to_thread(_read_local, p)
    return {"path": rel, "content": content, "error": error}


@app.post("/v1/opencode/file", dependencies=[Depends(auth)])
async def opencode_file_put(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _owner(request)
    p, rel = _safe_path(body.get("path", ""), make_parents=True)
    text = str(body.get("content", ""))
    if len(text) > MAX_FILE:
        raise HTTPException(400, "content over 512 KB")
    data = text.encode("utf-8")
    if len(data) > MAX_FILE:
        raise HTTPException(400, "content over 512 KB")
    tmp = p.with_name(p.name + ".tmp-" + uuid.uuid4().hex[:8])
    try:
        with tmp.open("wb") as f:
            f.write(data)
        os.replace(tmp, p)
    except OSError as e:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(500, f"could not write file: {_short(e)}") from None
    return {"ok": True, "path": rel, "bytes": len(data)}


# --------------------------------------------------------------------------- jobs
def _cleanup_locked() -> None:
    now = time.time()
    for jid, job in list(_JOBS.items()):
        if job["done"] and now - float(job["_t0"]) > JOB_TTL:
            _JOBS.pop(jid, None)
            job_journal.drop("oc", jid)


def _new_job(sid: str, model: str, text: str) -> str:
    with _LOCK:
        _cleanup_locked()
        if len(_JOBS) >= MAX_JOBS:
            old = min(_JOBS, key=lambda k: (not _JOBS[k]["done"], _JOBS[k]["_t0"]))  # finished ones first, then the oldest
            _JOBS.pop(old)
            job_journal.drop("oc", old)
        jid = uuid.uuid4().hex[:12]
        t0 = time.time()
        _JOBS[jid] = {"id": jid, "done": False, "error": "", "session": sid, "model": model,
                      "text": text, "files_changed": [],
                      "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0)), "_t0": t0}
        job_journal.save("oc", jid, _JOBS[jid])
    return jid


AGENT_PROMPT = (
    f"You are the owner's Homelab assistant, running in OpenCode on the home server ({platform.node()}, Ubuntu Linux, "
    f"user {getpass.getuser()}). You have full tools: shell, reading and editing files, web search (websearch), fetching web "
    "pages (webfetch) and subagents. Use them whenever they help, and search the web for anything recent or "
    "uncertain instead of guessing. Ask before anything destructive or hard to undo (deleting data, stopping "
    "services, changing system settings, sudo) unless the owner clearly asked for it. Reply in the owner's "
    "language, concisely, and say briefly what you checked or changed.")


def agent_model(hint: str) -> str:
    """The OpenCode model for agent mode. Blank = the preferred cloud model; a bare local Ollama name (what the
    local-chat picker shows, e.g. qwen3:14b) maps to the gaming PC provider, else the server's own Ollama."""
    h = str(hint or "").strip()
    if not h:
        return "opencode/" + (PREFERRED_MODEL or "big-pickle")
    if "/" in h and h.split("/", 1)[0] in ("opencode", "opencode-go", "gamingpc", "ollama"):
        return h
    try:
        rows = _as_list(_oc("GET", "/api/model", None, 8.0), "models", "data", "items")
    except HTTPException:
        rows = []
    for want in ("gamingpc", "ollama", "opencode"):
        for m in rows:
            if isinstance(m, dict) and str(m.get("providerID") or "") == want and str(m.get("id") or "") == h:
                return f"{want}/{h}"
    return "opencode/" + h


def _resolve_model(hint: str) -> tuple[str, str]:
    """Return (providerID, model) for a client hint like `opencode/x` or a bare model id."""
    hint = str(hint or "").strip()
    if not hint:
        return "", ""
    if "/" in hint:
        provider, name = hint.split("/", 1)
        return provider, name
    try:
        data = _oc("GET", "/api/model", None, min(OC_TIMEOUT, 8.0))
        for m in _as_list(data, "models", "data", "items"):
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or m.get("modelID") or m.get("name") or "")
            if hint not in (mid, str(m.get("name") or "")) and not mid.endswith("/" + hint):
                continue
            provider = m.get("providerID") or m.get("provider")
            pid = str(provider.get("id") or provider.get("name") or "") if isinstance(provider, dict) else str(provider or "")
            if not pid and isinstance(m.get("settings"), dict):
                pid = str(m["settings"].get("provider") or "")
            return pid or "opencode", mid or hint
    except HTTPException:
        pass
    return "opencode", hint  # OpenCode's built-in provider is the honest default when the catalog is down


def _approve_permissions(sid: str) -> int:
    """Best effort: apply the configured reply ONLY to requests belonging to this job's session ID."""
    try:
        data = _oc("GET", "/api/permission/request")
    except HTTPException:
        return 0
    count = 0
    for req in _as_list(data, "requests", "permissions", "items"):
        if not isinstance(req, dict):
            continue
        rsid = req.get("sessionID") or req.get("session_id") or ""
        if not rsid and isinstance(req.get("session"), dict):
            rsid = req["session"].get("id") or ""
        if not rsid and isinstance(req.get("properties"), dict):
            props = req["properties"]
            rsid = props.get("sessionID") or props.get("session_id") or ""
        if str(rsid) != sid:  # never approve another session's request
            continue
        rid = req.get("id") or req.get("requestID") or req.get("request_id")
        if not rid:
            continue
        quoted_sid = urllib.parse.quote(sid, safe="")
        quoted_rid = urllib.parse.quote(str(rid), safe="")
        try:
            _oc("POST", f"/api/session/{quoted_sid}/permission/{quoted_rid}/reply", {"decision": PERMISSION_REPLY})
            count += 1
        except HTTPException:
            continue
    return count


def _create_session(provider_id: str, model_name: str) -> str:
    created = _oc("POST", "/api/session", {})
    info = created.get("data") if isinstance(created, dict) and isinstance(created.get("data"), dict) else created
    sid = str(info.get("id") or "") if isinstance(info, dict) else ""
    if not sid:
        raise ValueError("OpenCode did not return a session id")
    quoted = urllib.parse.quote(sid, safe="")
    if model_name:
        _oc("POST", f"/api/session/{quoted}/model",
            {"model": {"id": model_name, "providerID": provider_id or "opencode"}})
    _approve_permissions(sid)  # anything already pending before the prompt
    return sid


def _create_and_prompt(prompt_text: str, provider_id: str, model_name: str) -> str:
    sid = _create_session(provider_id, model_name)
    _oc("POST", f"/api/session/{urllib.parse.quote(sid, safe='')}/prompt", {"text": prompt_text})
    return sid


def _prompt_async(prompt_text: str, provider_id: str, model_name: str) -> tuple[str, threading.Thread, list[str]]:
    """Create the session first and send the prompt in a thread. OpenCode's /prompt call can block until the
    whole agent turn is done; without this the phone saw an empty bubble until the answer finished."""
    sid = _create_session(provider_id, model_name)
    quoted = urllib.parse.quote(sid, safe="")
    problems: list[str] = []

    def send() -> None:
        try:
            _oc("POST", f"/api/session/{quoted}/prompt", {"text": prompt_text})
        except Exception as e:  # noqa: BLE001 - the poll loop reports this to the caller
            if "timed out" in str(e):    # the call lasted longer than our patience; the turn itself goes on
                return
            problems.append(_scrub(str(e))[:200])

    thread = threading.Thread(target=send, name=f"oc-prompt-{sid[:8]}", daemon=True)
    thread.start()
    return sid, thread, problems


def _extract_text(data: Any) -> str:
    # V2 messages use `type: "assistant"` and `content: [{type:"text", text:"..."}]`; older shapes use
    # `role` / `parts`. Never fall back to a user message's text - that would look like a fake answer.
    parts: list[str] = []
    for m in _as_list(data, "messages", "data", "items"):
        if not isinstance(m, dict):
            continue
        info = m.get("info") if isinstance(m.get("info"), dict) else {}
        role = str(m.get("role") or info.get("role") or "")
        kind = str(m.get("type") or "")
        if role and role != "assistant":
            continue
        if kind and kind != "assistant":
            continue
        content = m.get("parts", m.get("content"))
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for part in content if isinstance(content, list) else []:
            if (isinstance(part, dict) and str(part.get("type", "text")) in ("text", "output", "")
                    and part.get("text")):
                parts.append(str(part["text"]))
        if not parts and kind == "assistant" and m.get("text"):
            parts.append(str(m["text"]))
    return "\n".join(parts)


def _extract_error(data: Any) -> str:
    """Surface a failed assistant turn (e.g. region-blocked free model) instead of a blank answer."""
    for m in _as_list(data, "messages", "data", "items"):
        if not isinstance(m, dict) or str(m.get("type") or "") != "assistant":
            continue
        err = m.get("error")
        if isinstance(err, dict):
            return _scrub(err.get("message") or err.get("type") or err)
        if err:
            return _scrub(err)
    return ""


def _changed_files(t0: float) -> list[str]:
    """Workspace files whose mtime is at/after the job start. An inference from mtimes, not an edit log."""
    ws = WORKSPACE.resolve()
    out: list[str] = []
    for root, _dirs, files in os.walk(ws, followlinks=False):
        for name in files:
            try:
                resolved = (Path(root) / name).resolve()
                if not resolved.is_relative_to(ws) or resolved.stat().st_mtime < t0 - 1:
                    continue
                out.append(resolved.relative_to(ws).as_posix())
            except OSError:
                continue
            if len(out) >= 200:
                return sorted(out)
    return sorted(out)


def _run_job(jid: str, sid: str) -> None:
    job = _JOBS.get(jid)
    if job is None:
        return
    quoted = urllib.parse.quote(sid, safe="")
    t0 = float(job["_t0"])
    wait_supported = True
    last_text = ""
    still = 0
    wait_error = ""       # a long turn times out here again and again: only worth telling when no answer came
    try:
        while time.time() - t0 < MAX_JOB_SECONDS:
            _approve_permissions(sid)  # permission requests can appear AFTER the prompt too
            finished = False
            if wait_supported:
                try:
                    _oc("POST", f"/api/experimental/session/{quoted}/wait", None, min(OC_TIMEOUT, 20.0))
                    finished, wait_error = True, ""
                except HTTPException as e:
                    detail = str(e.detail)
                    if any(s in detail for s in ("HTTP 404", "invalid JSON", "unavailable")):
                        wait_supported = False  # fall back to polling messages
                    else:
                        wait_error = _scrub(e.detail)
            data = _oc("GET", f"/api/session/{quoted}/message")
            text = _extract_text(data)
            if text:
                job["text"] = text[:MAX_TEXT]
            failed = _extract_error(data)
            if failed:
                job["error"] = failed
                break
            if finished:
                break
            if text and text == last_text:
                still += 1
                if still >= 3:  # idle with a stable answer: treat as done without the wait endpoint
                    break
            else:
                still = 0
            last_text = text
            job_journal.save("oc", jid, job)  # survives an agent restart mid-answer
            time.sleep(1.0)
        else:
            job["error"] = f"no finished answer after {MAX_JOB_SECONDS // 60} minutes"
        if not job["error"] and not last_text and not _extract_text(data):
            job["error"] = wait_error
        job["files_changed"] = _changed_files(t0)
    except Exception as e:  # noqa: BLE001 - a worker must never die silently
        job["error"] = _short(e)
        try:
            job["files_changed"] = _changed_files(t0)
        except Exception:  # noqa: BLE001
            pass
    finally:
        job["done"] = True
        job_journal.save("oc", jid, job)


@app.post("/v1/opencode/job", dependencies=[Depends(auth)])
async def opencode_job_start(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _owner(request)
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(400, "type a prompt")
    if len(prompt) > MAX_PROMPT:
        raise HTTPException(400, f"prompt over {MAX_PROMPT} characters")
    rel = ""
    if body.get("path"):
        _, rel = _safe_path(str(body.get("path")))
        prompt = f"Working file (relative to the allowed OpenCode workspace): {rel}\n\n{prompt}"
    hint = str(body.get("model") or "").strip()
    provider, model = await asyncio.to_thread(_resolve_model, hint) if hint else ("", "")
    try:
        sid = await asyncio.to_thread(_create_and_prompt, prompt, provider, model)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, _short(e)) from None
    jid = _new_job(sid, model or hint, prompt)
    threading.Thread(target=_run_job, args=(jid, sid), daemon=True).start()
    return {"job": jid, "session": sid, "permissions": PERMISSION_NOTE}


@app.get("/v1/opencode/job/{jid}", dependencies=[Depends(auth)])
async def opencode_job_get(jid: str) -> Any:  # noqa: ANN401
    with _LOCK:
        _cleanup_locked()
        job = _JOBS.get(jid)
        view = dict(job) if job else None
    if view is None:
        raise HTTPException(404, "no such OpenCode job")
    t0 = float(view.pop("_t0", time.time()))
    view["ms"] = max(0, int((time.time() - t0) * 1000))
    return view


@app.post("/v1/opencode/job/{jid}/interrupt", dependencies=[Depends(auth)])
async def opencode_job_interrupt(request: Request, jid: str) -> Any:  # noqa: ANN401
    _owner(request)
    with _LOCK:
        job = _JOBS.get(jid)
    if job is None:
        raise HTTPException(404, "no such OpenCode job")
    quoted = urllib.parse.quote(str(job["session"]), safe="")
    try:
        await asyncio.to_thread(_oc, "POST", f"/api/session/{quoted}/interrupt", {})
    except HTTPException:
        pass  # best effort: the session may already be idle, or OpenCode may not expose the route
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True}


# --------------------------------------------------------------------------- conversation import
def _oc_conversations(only: set[str] | None = None) -> list[dict[str, Any]]:
    """Read OpenCode sessions and their user/assistant text straight from its SQLite DB (read-only); `only` = these ids."""
    if not OC_DB.exists():
        return []
    con = sqlite3.connect(f"file:{OC_DB}?mode=ro", uri=True)
    try:
        out: list[dict[str, Any]] = []
        for sid, title, created in con.execute(
                "select id, title, time_created from session_v2 order by time_created").fetchall():
            if only is not None and sid not in only:
                continue
            messages: list[dict[str, Any]] = []
            for typ, t, raw in con.execute(
                    "select type, time_created, data from session_message where session_id=? order by seq", (sid,)):
                if typ not in ("user", "assistant", "system"):
                    continue
                try:
                    j = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if typ == "user":
                    text = str(j.get("text") or "").strip()
                elif typ == "assistant":
                    parts = [str(p.get("text") or "") for p in (j.get("content") or [])
                             if isinstance(p, dict) and p.get("type") == "text" and p.get("text")]
                    text = "\n".join(x for x in parts if x).strip()
                else:
                    text = str(j.get("text") or "").strip()
                if text:
                    messages.append({"role": "user" if typ == "user" else "assistant", "text": text,
                                     "ts": int(t or created or 0)})
            if messages:
                out.append({"id": sid, "title": title or "OpenCode chat", "created": int(created or 0),
                            "messages": messages})
        return out
    finally:
        con.close()


def _read_imported() -> list[dict[str, Any]]:
    try:
        data = json.loads(IMPORTED_CHATS.read_text(encoding="utf-8"))
        return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_imported(chats: list[dict[str, Any]]) -> None:
    jsonfile.write(IMPORTED_CHATS, json.dumps(chats, ensure_ascii=False, indent=1), private=True)


@app.get("/v1/opencode/conversations", dependencies=[Depends(auth)])
async def opencode_conversations() -> Any:  # noqa: ANN401
    """Your OpenCode conversations: [{id,title,created,count}] for the phone's import picker."""
    chats = await asyncio.to_thread(_oc_conversations)
    return {"items": [{k: v for k, v in c.items() if k != "messages"} | {"count": len(c["messages"])}
                      for c in chats], "count": len(chats)}


@app.post("/v1/opencode/conversations/import", dependencies=[Depends(auth)])
async def opencode_conversations_import(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Import conversations into the agent's chat store. Body: {ids:[...]} or {all:true}.

    Returns the imported chats in the phone's AiChats format so the app can show them immediately:
    [{id,title,model,at,messages:[{role,content}]}].
    """
    _owner(request)
    wanted = body.get("ids")
    ids = {str(x) for x in wanted} if isinstance(wanted, list) else set()
    all_of_them = bool(body.get("all"))
    source = await asyncio.to_thread(_oc_conversations, None if all_of_them else ids)
    # imported again = brought up to date (the conversation may have gone on), never a second copy
    fresh = {c["id"] for c in source}
    imported = [c for c in _read_imported() if c.get("source_id") not in fresh]
    out: list[dict[str, Any]] = []
    for c in source:
        chat = {"id": "oc-" + c["id"][:12], "title": c["title"], "model": "", "at": c["created"],
                "messages": [{"role": m["role"], "content": m["text"]} for m in c["messages"]],
                "source": "opencode", "source_id": c["id"], "imported": int(time.time())}
        imported.append(chat)
        out.append(chat)
    if out:
        await asyncio.to_thread(_write_imported, imported)
    return {"imported": out, "count": len(out), "total": len(imported), "store": str(IMPORTED_CHATS)}


@app.get("/v1/opencode/conversations/imported", dependencies=[Depends(auth)])
async def opencode_conversations_imported() -> Any:  # noqa: ANN401
    """Conversations already imported into the agent, in phone AiChats format."""
    chats = _read_imported()
    return {"items": chats, "count": len(chats)}


@app.get("/v1/opencode/conversations/{sid}", dependencies=[Depends(auth)])
async def opencode_conversation(sid: str) -> Any:  # noqa: ANN401
    """One full conversation: {id,title,created,messages:[{role,text,ts}]}."""
    for c in await asyncio.to_thread(_oc_conversations, {sid}):
        return c
    raise HTTPException(404, "no such OpenCode conversation")


def resume_jobs() -> int:
    """Reattach poller threads to OpenCode sessions left running by an older agent process.

    Called once by agent.py after the routes are imported. The session lives in the separate OpenCode
    service, so the answer is still being produced; only this agent's poller was lost in the restart.
    """
    with _LOCK:
        pending = [(jid, str(job.get("session") or "")) for jid, job in _JOBS.items() if not job.get("done")]
    started = 0
    for jid, sid in pending:
        if not sid:
            with _LOCK:
                job = _JOBS.get(jid)
                if job is not None:
                    job["done"] = True
                    job["error"] = "the agent restarted; this job had no OpenCode session to reattach to"
                    job_journal.save("oc", jid, job)
            continue
        threading.Thread(target=_run_job, args=(jid, sid), daemon=True,
                         name=f"oc-resume-{jid[:8]}").start()
        started += 1
    return started
