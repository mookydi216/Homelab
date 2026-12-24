"""Ask a local AI model. The request goes to the big PC (a compute node) when the feature is set to use it and it
answers, and to a model on this server otherwise (`[local_ai] url = "http://127.0.0.1:11434"` in config.toml, Ollama
or llama.cpp). Every use is a feature the owner turned on in compute.json; nothing is called while it is off."""

from __future__ import annotations

import base64
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from compute import Compute
import job_journal


class Disabled(PermissionError):
    pass


class Unavailable(OSError):
    pass


def _usage_tokens(data: Any) -> int:
    """Token count from an OpenAI `usage` block or Ollama's native eval counts (0 when the provider omits them)."""
    if not isinstance(data, dict):
        return 0
    u = data.get("usage")
    if isinstance(u, dict):
        total = u.get("total_tokens")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            return int(total)
        p, c = u.get("prompt_tokens"), u.get("completion_tokens")
        if isinstance(p, (int, float)) or isinstance(c, (int, float)):
            return int(p or 0) + int(c or 0)
    p, c = data.get("prompt_eval_count"), data.get("eval_count")
    if isinstance(p, (int, float)) or isinstance(c, (int, float)):
        return int(p or 0) + int(c or 0)
    return 0


def _err(e: Exception) -> str:
    """A short, non-secret reason for a job error (an owner-chosen URL may carry an API key in an exception)."""
    s = " ".join(str(e).split())
    return s[:300] or e.__class__.__name__


def _real_url(url: str) -> bool:
    """Only real http(s) endpoints are ever contacted, never a file: or a relative path."""
    try:
        p = urllib.parse.urlparse(str(url).strip())
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.hostname)


# Live chat jobs (the encrypted phone channel buffers requests/responses, so the phone starts a job and polls it
# instead of holding an SSE connection open). Jobs are in memory only: a server restart forgets them, same as the
# other job stores in this agent.
_stream_jobs: dict[str, dict[str, Any]] = {}
_stream_lock = threading.Lock()
MAX_STREAM_JOBS = 40


def _journal(job: dict[str, Any]) -> None:
    """Best-effort snapshot while the answer streams; a restart must not lose what the phone already saw."""
    jid = str(job.get("id") or "")
    if not jid:
        return
    try:
        job_journal.save("chat", jid, job)
    except Exception:  # noqa: BLE001 - journaling must never break a chat
        pass


# Restore the phone's chat jobs from a previous agent process. OpenCode keeps computing in its own service,
# so a cloud/agent job could be reattached; a plain model stream lost its socket and is closed honestly.
for _jid, _saved in job_journal.load("chat").items():
    _saved["stop"] = threading.Event()
    if not _saved.get("done"):
        _saved["done"] = True
        _saved["finished"] = _saved.get("finished") or time.time()
        _saved["error"] = (str(_saved.get("error") or "") + " | the agent restarted; send again to continue").strip(" |")
    _stream_jobs[_jid] = _saved


# Review LOCAL-01: one overall budget for a streamed answer across every place it tries (the watch gives up
# after 330 s), and a sweep that closes chat jobs nothing has finished for far longer than that.
STREAM_BUDGET_S = 300.0
STALE_JOB_S = 40 * 60   # above the OpenCode agent budget (30 min in routes_home), so only truly dead jobs

# 2026-12-02: which per-machine service address a feature talks to (compute node "services" map).
_SERVICE_FOR = {"stt": "whisper", "tagging": "immich_ml"}


def _cap_jobs() -> None:
    """Keep the job store bounded: forget the oldest finished chat or pull jobs."""
    now = time.time()
    for j in _stream_jobs.values():
        if not j.get("done") and j.get("kind") != "pull" and now - float(j.get("started") or now) > STALE_JOB_S:
            j["done"], j["finished"] = True, now
            j["error"] = (str(j.get("error") or "") + " | the AI stopped answering").strip(" |")
            stop = j.get("stop")
            if stop is not None:
                stop.set()
    old = sorted((k for k, j in _stream_jobs.items() if j.get("done")), key=lambda k: _stream_jobs[k].get("started", 0))
    for k in old[:-MAX_STREAM_JOBS]:
        del _stream_jobs[k]


class LocalAI:
    def __init__(self, compute: Compute, cfg: dict[str, Any]) -> None:
        self.compute = compute
        self.cfg = cfg or {}

    def server_node(self) -> dict[str, Any] | None:
        url = str(self.cfg.get("url", "")).strip()
        return {"name": "this server", "url": url.rstrip("/"), "api_key": str(self.cfg.get("api_key", "")), "model": str(self.cfg.get("model", ""))} if url else None

    def where_now(self, feature: str, wake: float = 0) -> list[tuple[str, dict[str, Any]]]:
        """The places to try, in order: [(label, node dict)].

        A machine that runs more than Ollama (the gaming PC: whisper on :8000, Immich ML on :3003) lists those in
        `services`; the right address is used for the feature instead of its Ollama URL (2026-12-02)."""
        f = self.compute.feature(feature)
        out: list[tuple[str, dict[str, Any]]] = []
        if f["where"] in ("auto", "pc"):
            nid = self.compute.pick("heavy", wait=wake)
            if nid:
                node = dict(self.compute.state["nodes"][nid])
                url = str((node.get("services") or {}).get(_SERVICE_FOR.get(feature, feature)) or "").strip()
                if url:
                    node["url"] = url.rstrip("/")
                out.append((node["name"], node))
        if f["where"] in ("auto", "server"):
            s = self.server_node()
            if s:
                out.append(("this server", s))
        return out

    def ollama_places(self) -> list[dict[str, Any]]:
        """The Ollama endpoints model management may touch: the first PC node and this server, same as where_now()."""
        out: list[dict[str, Any]] = []
        # secret=True: the masked value from nodes() would not authenticate a pull or a delete.
        for n in self.compute.nodes(secret=True).values():
            url = str(n.get("url", "")).strip().rstrip("/")
            if url and _real_url(url):
                out.append({"where": "pc", "name": str(n.get("name") or "the big PC"), "url": url,
                            "api_key": str(n.get("api_key") or "")})
                break  # the same single PC node GET /v1/ai/models uses
        s = self.server_node()
        url = s["url"] if s else "http://127.0.0.1:11434"  # same default GET /v1/ai/models assumes
        key = str(s.get("api_key") or "") if s else ""
        if _real_url(url):
            out.append({"where": "server", "name": "this server", "url": url, "api_key": key})
        return out

    def chat(self, feature: str, messages: list[dict[str, Any]], max_tokens: int = 700, wake: float = 0, model: str = "") -> dict[str, Any]:
        f = self.compute.feature(feature)
        if not f["on"]:
            raise Disabled(f"{feature} is switched off (Settings > Other machines > AI features)")
        places = self.where_now(feature, wake)
        if not places:
            raise Unavailable("no AI is reachable: the big PC is off or not set up, and this server has no model ([local_ai] in config.toml)")
        last: Exception | None = None
        for label, node in places:
            t = time.time()
            try:
                chosen = model or f["model"] or node.get("model", "") or self._any_model(node)
                out = self.compute._req(node, "/v1/chat/completions", {"model": chosen, "messages": messages,
                                                                       "max_tokens": max(1, min(int(max_tokens), 4000)), "stream": False}, 300)
                return {"text": str(out["choices"][0]["message"].get("content") or "").strip(), "where": label,
                        "ms": int((time.time() - t) * 1000), "model": chosen, "tokens": _usage_tokens(out)}
            except Exception as e:  # noqa: BLE001 - try the next place
                last = e
        raise Unavailable(f"the AI did not answer ({last})")

    def chat_stream_start(self, feature: str, messages: list[dict[str, Any]], max_tokens: int = 700,
                          wake: float = 0, model: str = "", show_thinking: bool = False) -> str:
        """Start a token-by-token chat in a background thread; return the job id the phone polls.

        The phone's encrypted transport is request/response buffered, so it cannot hold a real SSE socket open.
        This reads the node's SSE stream here on the server and exposes the growing text through a poll endpoint.
        The plain `chat` above is kept as a fallback for older servers / phones.
        """
        f = self.compute.feature(feature)
        if not f["on"]:
            raise Disabled(f"{feature} is switched off (Settings > Other machines > AI features)")
        jid = secrets.token_hex(6)
        job: dict[str, Any] = {"id": jid, "kind": "chat", "text": "", "reasoning": "", "done": False, "error": "", "model": str(model or ""),
                               "where": "", "tokens": 0, "request_thinking": bool(show_thinking),
                               "stop": threading.Event(), "started": time.time(), "finished": 0.0}
        with _stream_lock:
            _stream_jobs[jid] = job
            _cap_jobs()
        _journal(job)
        # Keep a copy of the messages: the caller's dict is not mutated, but a detached list makes the worker safe
        # even if the request body goes away right after this call returns.
        threading.Thread(target=self._stream_worker,
                         args=(jid, feature, list(messages), max(1, min(int(max_tokens), 4000)), wake, str(model or "")[:80], bool(show_thinking)),
                         name=f"ai-chat-{jid}", daemon=True).start()
        return jid

    def _stream_worker(self, jid: str, feature: str, messages: list[dict[str, Any]], max_tokens: int,
                       wake: float, model: str, show_thinking: bool = False) -> None:
        job = _stream_jobs.get(jid)
        if job is None:
            return
        f = self.compute.feature(feature)
        places = self.where_now(feature, wake)
        if not places:
            self._stream_finish(job, error="no AI is reachable: the big PC is off or not set up, and this server has no model ([local_ai] in config.toml)")
            return
        last: Exception | None = None
        job["_deadline"] = time.time() + STREAM_BUDGET_S
        for label, node in places:
            if job["stop"].is_set() or time.time() >= job["_deadline"]:
                break
            chosen = model or f["model"] or node.get("model", "") or self._any_model(node)
            with _stream_lock:
                job["model"], job["where"] = chosen, label
            try:
                self._stream_req(node, chosen, messages, max_tokens, job, show_thinking)
                break
            except Exception as e:  # noqa: BLE001 - try the next place, same fallback as chat()
                if job["stop"].is_set():   # Stop closed the connection under us: keep what was written so far
                    break
                last = e
                with _stream_lock:
                    job["text"] = ""  # a half-answer from a dead node must not be mixed with the next node's answer
                    job["reasoning"] = ""
        else:
            last = last or OSError("no AI answered")
        if not job["stop"].is_set():
            self._stream_finish(job, error="" if job["text"] else f"the AI did not answer ({last})")

    def _stream_req(self, node: dict[str, Any], model: str, messages: list[dict[str, Any]],
                    max_tokens: int, job: dict[str, Any], show_thinking: bool = False) -> None:
        """Read an OpenAI-style SSE response line by line, appending each `choices[0].delta.content` token.

        urllib.request's streaming response is used rather than the compute node's buffered `_req` (which reads the
        whole body and parses one JSON object) - the requests library is not a dependency of this agent.
        """
        body = {"model": model, "messages": messages, "max_tokens": max_tokens, "stream": True,
                "stream_options": {"include_usage": True}}  # ask for a final usage chunk (ignored by older servers)
        if show_thinking:
            # Ollama's OpenAI-compatible endpoint uses chat_template_kwargs for Qwen3-style reasoning; the flat
            # `think` flag is accepted by a few other servers. Both are dropped together on a 400 below.
            body["chat_template_kwargs"] = {"enable_thinking": True}
            body["think"] = True
        headers = {"Content-Type": "application/json"}
        if node.get("api_key"):
            headers["Authorization"] = "Bearer " + node["api_key"]

        def send(payload: dict[str, Any]) -> Any:
            q = urllib.request.Request(node["url"] + "/v1/chat/completions", data=json.dumps(payload).encode(),
                                       headers=headers, method="POST")
            left = max(5.0, float(job.get("_deadline") or time.time() + STREAM_BUDGET_S) - time.time())
            return urllib.request.urlopen(q, timeout=min(120.0, left))  # noqa: S310 - the owner chose this address

        try:
            r = send(body)
        except urllib.error.HTTPError as he:
            if he.code != 400:
                raise
            # An older endpoint may not know `stream_options` or the thinking flags: retry without the extras.
            he.close()
            body.pop("stream_options", None)
            body.pop("chat_template_kwargs", None)
            body.pop("think", None)
            r = send(body)
        job["_resp"] = r   # stream_stop() closes it so a hung read ends at once
        with r:
            for raw in r:
                if job["stop"].is_set():
                    return
                if time.time() >= float(job.get("_deadline") or 1e18):
                    raise TimeoutError("the AI took longer than the 5-minute limit")
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    # A final usage-only chunk has no choices; read it before this guard skips it.
                    n = _usage_tokens(chunk)
                    if n:
                        with _stream_lock:
                            job["tokens"] = n
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    # Different servers name the reasoning channel differently; collect whichever they send.
                    reason = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking")
                    if piece or reason:
                        with _stream_lock:
                            if piece:
                                job["text"] += str(piece)
                            if reason:
                                job["reasoning"] += str(reason)
                            if time.time() - float(job.get("_jsave") or 0) > 3:
                                job["_jsave"] = time.time()
                                _journal(job)
                elif line.startswith("{"):
                    # An endpoint that ignores `stream: true` and sends one normal JSON reply: reveal it as one chunk.
                    try:
                        whole = json.loads(line)
                        message = whole["choices"][0].get("message") or {}
                        piece = message.get("content")
                        reason = message.get("reasoning_content") or message.get("reasoning") or message.get("thinking")
                    except (ValueError, KeyError, IndexError, TypeError):
                        continue
                    n = _usage_tokens(whole)
                    with _stream_lock:
                        if piece:
                            job["text"] += str(piece)
                        if reason:
                            job["reasoning"] += str(reason)
                        if n:
                            job["tokens"] = n
                    _journal(job)
                    return

    @staticmethod
    def _stream_finish(job: dict[str, Any], error: str = "") -> None:
        with _stream_lock:
            job["done"] = True
            job["error"] = error
            job["finished"] = time.time()
        _journal(job)

    def _any_model(self, node: dict[str, Any]) -> str:
        """No model chosen anywhere ("Automatic"): the machine's best chat model (Ollama refuses an empty name with 400)."""
        try:
            names = [m.get("name", "") for m in (self.compute._req(node, "/api/tags", None, 5) or {}).get("models", [])]
        except Exception:  # noqa: BLE001
            names = []
        for pref in ("qwen3:14b", "gemma3:12b", "qwen2.5-coder:14b", "llama3.2:3b"):
            if pref in names:
                return pref
        return next((n for n in names if "embed" not in n and "moondream" not in n), "llama3.2:3b")

    def describe_image(self, feature: str, jpeg: bytes, prompt: str, max_tokens: int = 120) -> dict[str, Any]:
        url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
        return self.chat(feature, [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": url}}]}], max_tokens)


# --------------------------------------------------------------------------- stream job helpers
def stream_view(jid: str) -> dict[str, Any] | None:
    """What the phone's poll endpoint sees: growing text/reasoning, model, machine, elapsed ms, tokens and any error."""
    with _stream_lock:
        j = _stream_jobs.get(str(jid))
        if j is None or j.get("kind") == "pull":
            return None
        end = j.get("finished") or time.time()  # freeze the timer once the answer is done
        return {"text": j["text"], "reasoning": str(j.get("reasoning") or ""), "done": j["done"],
                "model": j["model"], "where": j["where"], "error": j["error"],
                "ms": max(0, int((end - j["started"]) * 1000)), "tokens": int(j.get("tokens") or 0),
                "steps": list(j.get("steps") or []),  # OpenCode tools + subagents (empty for Ollama)
                "activity": list(j.get("activity") or [])}  # ordered thought/tool parts, one message each


def stream_stop(jid: str) -> bool:
    """Ask a running chat job to stop; its partial text is kept for the phone to show."""
    with _stream_lock:
        j = _stream_jobs.get(str(jid))
        if j is None or j.get("kind") == "pull":
            return False
        j["stop"].set()
        j["done"] = True
        j["finished"] = time.time()
        resp = j.pop("_resp", None)
    _journal(j)
    if resp is not None:
        try:
            resp.close()
        except Exception:  # noqa: BLE001 - already closed / mid-read
            pass
    return True


# --------------------------------------------------------------------------- Ollama model management (job + poll)
def ollama_places() -> list[dict[str, Any]]:
    """Module-level access to the configured Ollama endpoints (lazy import: smart imports this module at load)."""
    from smart import ai as _ai  # noqa: PLC0415 - avoids a circular import at module load
    return _ai.ollama_places()


def _place(where: str) -> dict[str, Any]:
    w = str(where or "")
    for p in ollama_places():
        if p["where"] == w:
            return p
    raise Unavailable(f"{w or 'that place'} is not configured for Ollama model management")


def _ollama_req(place: dict[str, Any], path: str, body: Any = None, timeout: float = 5, method: str = "") -> Any:
    """One short JSON request to an Ollama native API on an owner-chosen http(s) endpoint."""
    headers = {"Content-Type": "application/json"}
    if place.get("api_key"):
        headers["Authorization"] = "Bearer " + place["api_key"]
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(place["url"].rstrip("/") + path, data=data, headers=headers,
                                 method=method or ("POST" if data is not None else "GET"))
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the owner chose this address
        raw = r.read(1 << 20)
    return json.loads(raw) if raw else {}


def ollama_tags(place: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """(models, error) from GET /api/tags; an unreachable place comes back as an empty list plus a reason."""
    try:
        data = _ollama_req(place, "/api/tags", timeout=5)
    except Exception as e:  # noqa: BLE001
        return [], _err(e)
    models = data.get("models") or []
    return [m for m in models if isinstance(m, dict)], ""


def ollama_delete(where: str, name: str) -> None:
    """Delete a model on one place. Any failure is raised so the route can report it honestly."""
    _ollama_req(_place(where), "/api/delete", {"name": name}, timeout=5, method="DELETE")


def model_pull_start(where: str, name: str) -> str:
    """Start pulling a model on one Ollama place; return the job id the caller polls."""
    place = _place(where)
    jid = secrets.token_hex(6)
    job: dict[str, Any] = {"id": jid, "kind": "pull", "status": "starting", "progress": 0, "completed": 0,
                           "total": 0, "done": False, "error": "", "model": name, "where": str(where),
                           "stop": threading.Event(), "started": time.time(), "finished": 0.0}
    with _stream_lock:
        _stream_jobs[jid] = job
        _cap_jobs()
    threading.Thread(target=_pull_worker, args=(jid, place, name), name=f"ollama-pull-{jid}", daemon=True).start()
    return jid


def _pull_worker(jid: str, place: dict[str, Any], name: str) -> None:
    """Read Ollama's NDJSON pull stream and publish progress through the shared job store."""
    job = _stream_jobs.get(jid)
    if job is None:
        return
    headers = {"Content-Type": "application/json"}
    if place.get("api_key"):
        headers["Authorization"] = "Bearer " + place["api_key"]
    body = json.dumps({"name": name, "stream": True}).encode()
    req = urllib.request.Request(place["url"].rstrip("/") + "/api/pull", data=body, headers=headers, method="POST")
    success = False
    try:
        with urllib.request.urlopen(req, timeout=300) as r:  # noqa: S310 - the owner chose this address
            for raw in r:
                if job["stop"].is_set():
                    break  # closing the reader is the best-effort cancel we can give Ollama
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                status = str(item.get("status") or "")
                with _stream_lock:
                    if status:
                        job["status"] = status
                    c, t = item.get("completed"), item.get("total")
                    if isinstance(c, (int, float)) and not isinstance(c, bool):
                        job["completed"] = int(c)
                    if isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0:
                        job["total"] = int(t)
                    if job["total"] > 0:
                        job["progress"] = max(0, min(100, int(job["completed"] * 100 / job["total"])))
                if status == "success":
                    success = True
                    with _stream_lock:
                        job["progress"] = 100
                    break
    except Exception as e:  # noqa: BLE001
        with _stream_lock:
            job["error"] = _err(e)
    finally:
        with _stream_lock:
            job["done"] = True
            job["finished"] = time.time()
            if success:
                job["status"] = "success"
            elif job["stop"].is_set() and not job["error"]:
                job["status"] = "stopped"  # Ollama may still be pulling: the client only stopped reading


def model_pull_view(jid: str) -> dict[str, Any] | None:
    """Poll shape: {id, status, progress, completed, total, done, error, model, where, ms, started}."""
    with _stream_lock:
        j = _stream_jobs.get(str(jid))
        if j is None or j.get("kind") != "pull":
            return None
        end = j.get("finished") or time.time()
        return {"id": j["id"], "status": str(j.get("status") or ""), "progress": max(0, min(100, int(j.get("progress") or 0))),
                "completed": int(j.get("completed") or 0), "total": int(j.get("total") or 0), "done": bool(j["done"]),
                "error": str(j.get("error") or ""), "model": str(j.get("model") or ""), "where": str(j.get("where") or ""),
                "ms": max(0, int((end - j["started"]) * 1000)), "started": j["started"]}


def model_pull_stop(jid: str) -> bool:
    """Ask a pull job to stop reading its stream. Best-effort: Ollama may finish the download server-side."""
    with _stream_lock:
        j = _stream_jobs.get(str(jid))
        if j is None or j.get("kind") != "pull":
            return False
        j["stop"].set()
        j["done"] = True
        j["finished"] = time.time()
        j["status"] = "stopped"
        return True


# --------------------------------------------------------------------------- status helpers
def where_word(where: str) -> str:
    """A friendly word for the machine that answered an AI request."""
    w = str(where or "")
    return "this server" if w in ("this server", "server", "local") else (w or "unknown")


def chat_line(result: dict[str, Any]) -> str:
    """One line for a chat result: a text snippet, where it ran and how long it took."""
    r = result or {}
    bits = [str(r.get("text") or "")[:60] or "no answer"]
    if r.get("where"):
        bits.append(where_word(r["where"]))
    if r.get("ms") is not None:
        bits.append(latency_text(int(r["ms"])))
    return " · ".join(bits)


def latency_text(ms: float) -> str:
    """A response time in plain words: '340 ms' or '1.2 s'."""
    m = int(ms or 0)
    return f"{m} ms" if m < 1000 else f"{m / 1000:.1f} s"


def places_line(places: list[tuple[str, dict[str, Any]]]) -> str:
    """The places an AI request will try, in order, as readable text."""
    names = [str(p[0]) for p in (places or []) if p]
    return " → ".join(names) if names else "no AI available"


def model_label(model: str) -> str:
    """A short model name for a chip: strip the ':latest' tag."""
    m = str(model or "").strip()
    return m[:-7] if m.endswith(":latest") else (m or "automatic")
