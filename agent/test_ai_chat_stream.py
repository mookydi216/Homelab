"""The local-AI chat stream: live OpenCode text before a message is complete, plus a visible starting step.

Live streaming is job + polling on the phone side; OpenCode's /message endpoint only reveals an assistant message
when it is finished, so the server also follows /api/event. These tests pin both halves without a real model call.
"""

import json
import threading

import routes_opencode as ro


class _Sse:
    def __init__(self, lines):
        self.lines = list(lines)
        self.entered = None

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *args):
        return False

    def readline(self):
        return self.lines.pop(0) if self.lines else b""


def _event(kind, sid, delta):
    return b"data: " + json.dumps({"type": kind, "data": {"sessionID": sid, "delta": delta}}).encode() + b"\n"


def test_live_events_collect_only_this_session(monkeypatch):
    lines = [b": heartbeat\n", _event("session.text.delta", "mine", "Hel"),
             _event("session.text.delta", "other", "WRONG"),
             _event("session.reasoning.delta", "mine", "thinking "),
             _event("session.text.delta", "mine", "lo"), b"data: not-json\n"]
    opened = []

    def fake_urlopen(req, timeout=None):
        opened.append((req.full_url, req.get_header("Accept"), timeout))
        return _Sse(lines)

    monkeypatch.setattr(ro.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(ro, "_auth_headers", lambda accept="application/json": {"Accept": accept})
    state = {"text": "", "reasoning": "", "error": ""}
    ro._live_events("mine", state, threading.Event())
    assert state == {"text": "Hello", "reasoning": "thinking ", "error": ""}
    assert opened == [("http://127.0.0.1:4096/api/event", "text/event-stream", 60)]


def test_cloud_chat_publishes_streamed_tokens_before_the_message_is_done(monkeypatch):
    monkeypatch.setattr(ro, "_resolve_model", lambda model: ("opencode", "test-model"))
    monkeypatch.setattr(ro, "_prompt_async", lambda *a: ("ses_test", None, []))
    monkeypatch.setattr(ro, "_approve_permissions", lambda sid: 0)
    monkeypatch.setattr(ro, "_follow_subagents", lambda steps, state: False)
    monkeypatch.setattr(ro, "_extract_error", lambda data: "")
    monkeypatch.setattr(ro, "_oc", lambda method, path, body=None, timeout=None: {
        "messages": [{"type": "assistant", "time": {"created": 1}, "content": []},
                     {"type": "idle", "time": {"created": 2}}]})

    seen = []

    def fake_live(sid, state, finished, stop=None):
        state["text"] = "a token at a time"
        state["reasoning"] = "the model's thoughts"
        finished.set()

    monkeypatch.setattr(ro, "_live_events", fake_live)
    r = ro.cloud_chat([{"role": "user", "content": "hello"}], "opencode/test-model", progress=seen.append)
    assert r["text"] == "a token at a time"
    assert r["reasoning"] == "the model's thoughts"
    assert seen and seen[0]["text"] == "a token at a time"  # visible while the turn was still running
    assert seen[0]["activity"][0] == {"kind": "thought", "id": "live", "text": "the model's thoughts",
                                      "model": "test-model", "live": True}
    assert not r["error"]


def test_session_activity_keeps_thought_tool_thought_tool_order():
    """The phone shows one message per part, in the order the agent produced them."""
    data = {"messages": [{
        "type": "assistant", "id": "m1", "time": {"created": 1},
        "model": {"id": "big-pickle"},
        "tokens": {"input": 15177, "output": 3, "reasoning": 9, "cache": {"read": 0, "write": 0}},
        "content": [
            {"type": "reasoning", "id": "p1", "text": "I should check the disk."},
            {"type": "tool", "id": "p2", "name": "read", "state": {
                "status": "completed", "input": {"path": "/etc/hosts"},
                "content": [{"type": "text", "text": "ok"}]}},
            {"type": "reasoning", "id": "p3", "text": "Now I know."},
            {"type": "tool", "id": "p4", "name": "shell", "state": {
                "status": "running", "input": {"command": "df -h"}}},
            {"type": "text", "text": "Here is the answer."},
        ], "finish": "stop"},
        {"type": "idle", "time": {"created": 2}}]}

    a = ro.session_activity(data)
    assert [x["kind"] for x in a["activity"]] == ["thought", "tool", "thought", "tool"]
    assert a["activity"][1]["name"] == "read" and a["activity"][1]["out"] == "ok"
    assert a["activity"][3]["status"] == "running"
    assert a["activity"][0]["model"] == "big-pickle" and a["activity"][0]["tokens"] == 15189
    assert a["text"] == "Here is the answer." and a["done"] is True


def test_live_thought_is_dropped_once_real_parts_appear():
    act = {"activity": [{"kind": "thought", "id": "p1", "text": "real thought"}]}
    ro._merge_live_thought(act, "real thought is longer now", "test-model")
    assert [a["id"] for a in act["activity"]] == ["p1"]
    assert act["activity"][0]["text"] == "real thought is longer now"
    ro._merge_live_thought(act, "", "test-model")
    assert [a["id"] for a in act["activity"]] == ["p1"]


def test_cloud_chat_without_progress_keeps_the_old_blocking_call(monkeypatch):
    made = []

    def create(prompt, provider, model):
        made.append((prompt, provider, model))
        return "ses_blocking"

    monkeypatch.setattr(ro, "_resolve_model", lambda model: ("opencode", "test-model"))
    monkeypatch.setattr(ro, "_create_and_prompt", create)
    monkeypatch.setattr(ro, "_approve_permissions", lambda sid: 0)
    monkeypatch.setattr(ro, "_follow_subagents", lambda steps, state: False)
    monkeypatch.setattr(ro, "_extract_error", lambda data: "")
    monkeypatch.setattr(ro, "_oc", lambda method, path, body=None, timeout=None: {
        "messages": [{"type": "assistant", "time": {"created": 1},
                      "content": [{"type": "text", "text": "done"}]},
                     {"type": "idle", "time": {"created": 2}}]})
    r = ro.cloud_chat([{"role": "user", "content": "hello"}], "opencode/test-model", live_events=False)
    assert r["text"] == "done" and len(made) == 1


def test_stop_keeps_the_text_written_so_far(monkeypatch):
    import threading
    import time

    import localai
    saved = []
    monkeypatch.setattr(localai, "_journal", lambda job: saved.append(bool(job["done"])))
    reading, closed = threading.Event(), threading.Event()

    class Answer:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def close(self): closed.set()

        def __iter__(self):
            yield b'data: {"choices": [{"delta": {"content": "Half an answer"}}]}'
            reading.set()
            closed.wait(5)
            raise ValueError("read of closed file")

    class Compute:
        def feature(self, f): return {"on": True, "model": "m", "where": "server"}

    monkeypatch.setattr(localai.urllib.request, "urlopen", lambda *a, **k: Answer())
    ai = localai.LocalAI(Compute(), {"url": "http://127.0.0.1:9"})
    jid = ai.chat_stream_start("chat", [{"role": "user", "content": "hi"}])
    assert reading.wait(5) and localai.stream_stop(jid)
    time.sleep(0.2)
    v = localai.stream_view(jid)
    assert v["text"] == "Half an answer" and v["done"] and saved[-1]
