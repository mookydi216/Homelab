"""OC-01: cloud chat backs off on quiet turns and never polls child sessions faster than 1 Hz."""
from __future__ import annotations

import routes_opencode as ro


def test_cloud_chat_backs_off_when_the_view_does_not_change(monkeypatch):
    clock = [1000.0]
    sleeps: list[float] = []
    calls = {"permission": 0, "child": 0, "message": 0}

    monkeypatch.setattr(ro.time, "time", lambda: clock[0])

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(ro.time, "sleep", fake_sleep)
    monkeypatch.setattr(ro, "_resolve_model", lambda model: ("opencode", "test-model"))
    monkeypatch.setattr(ro, "_prompt_async", lambda *a: ("ses_test", None, []))
    monkeypatch.setattr(ro, "_extract_error", lambda data: "")

    def permissions(sid: str) -> int:
        calls["permission"] += 1
        return 0

    def children(steps, state):  # noqa: ANN001, ANN202
        calls["child"] += 1
        return False

    def live(sid, state, finished, stop=None):  # noqa: ANN001, ANN202
        return None

    def oc(method: str, path: str, body=None, timeout=None):  # noqa: ANN001, ANN202
        if path == "/api/permission/request":
            return {"requests": []}
        if path.endswith("/message"):
            calls["message"] += 1
            if calls["message"] >= 8:
                return {"messages": [
                    {"type": "assistant", "time": {"created": 1},
                     "content": [{"type": "text", "text": "done"}]},
                    {"type": "idle", "time": {"created": 2}},
                ]}
            return {"messages": [{"type": "idle", "time": {"created": 1}}]}
        return {}

    monkeypatch.setattr(ro, "_approve_permissions", permissions)
    monkeypatch.setattr(ro, "_follow_subagents", children)
    monkeypatch.setattr(ro, "_live_events", live)
    monkeypatch.setattr(ro, "_oc", oc)

    result = ro.cloud_chat([{"role": "user", "content": "hello"}], "opencode/test-model",
                           timeout=60, progress=lambda _act: None)
    assert result["text"] == "done"
    assert calls["message"] == 8
    assert sleeps[:4] == [1.2, 1.6, 3.0, 4.0], sleeps
    assert 1 < calls["permission"] <= 5, calls
    assert calls["child"] == calls["message"]


def test_follow_subagents_is_throttled_to_one_hz(monkeypatch):
    clock = [500.0]
    monkeypatch.setattr(ro.time, "time", lambda: clock[0])
    calls = []

    def oc(method: str, path: str, body=None, timeout=None):  # noqa: ANN001, ANN202
        calls.append(path)
        return {"messages": [{"type": "idle", "time": {"created": 1}}]}

    monkeypatch.setattr(ro, "_oc", oc)
    state: dict = {}
    steps = [{"session": "ses_child"}]
    assert ro._follow_subagents(steps, state) is True  # an idle-only child is still "not answered"
    clock[0] += 0.5
    assert ro._follow_subagents(steps, state) is True
    assert len(calls) == 1, "a half-second repeat must reuse the last child answer"
    clock[0] += 0.6
    assert ro._follow_subagents(steps, state) is True
    assert len(calls) == 2


def test_child_details_stay_on_the_step_between_two_looks(monkeypatch):
    clock = [500.0]
    monkeypatch.setattr(ro.time, "time", lambda: clock[0])
    part = {"type": "tool", "tool": "bash", "state": {"status": "running", "input": {"command": "ls"}}}
    monkeypatch.setattr(ro, "_oc", lambda *a, **k: {"messages": [{"type": "assistant", "content": [part]}]})
    state: dict = {}
    for _ in range(2):                                   # the parent's steps are new objects every round
        step = {"session": "ses_child", "status": "completed"}
        assert ro._follow_subagents([step], state) is True
        assert (step["status"], step["now"], step["tools"]) == ("running", "bash ls", 1)
        clock[0] += 0.5


def test_pictures_without_a_name_do_not_break_the_answer():
    act = ro.session_activity({"messages": [{"type": "assistant", "content": [
        {"type": "text", "text": "here", "images": [{"data": "AAAA"}, {"data": "BBBB"}]}, {"type": "file", "path": "x"}]}]})
    assert [i["name"] for i in act["images"]] == ["Photo 1", "Photo 2"] and act["text"] == "here"
    assert act["files"][0]["name"] == "chat-file-2"


def test_job_that_outlasted_the_wait_call_ends_without_an_error(monkeypatch):
    monkeypatch.setattr(ro.time, "sleep", lambda _s: None)
    monkeypatch.setattr(ro, "_approve_permissions", lambda _sid: 0)
    monkeypatch.setattr(ro, "_changed_files", lambda _t: [])
    monkeypatch.setattr(ro.job_journal, "save", lambda *a: None)
    waits = []

    def oc(method, path, body=None, timeout=None):  # noqa: ANN001, ANN202
        if path.endswith("/wait"):
            waits.append(1)
            if len(waits) == 1:
                raise ro.HTTPException(502, "opencode POST failed: timed out")
            return {}
        return {"messages": [{"type": "assistant", "content": [{"type": "text", "text": "42"}]}]}
    monkeypatch.setattr(ro, "_oc", oc)
    ro._JOBS["j1"] = {"id": "j1", "done": False, "error": "", "text": "question", "session": "s", "_t0": ro.time.time()}
    try:
        ro._run_job("j1", "s")
        assert ro._JOBS["j1"]["done"] and ro._JOBS["j1"]["text"] == "42" and ro._JOBS["j1"]["error"] == ""
    finally:
        ro._JOBS.pop("j1", None)


def test_a_full_job_list_forgets_a_finished_one_first(monkeypatch):
    dropped = []
    monkeypatch.setattr(ro.job_journal, "save", lambda *a: None)
    monkeypatch.setattr(ro.job_journal, "drop", lambda ns, jid: dropped.append(jid))
    now = ro.time.time()
    monkeypatch.setattr(ro, "_JOBS", {f"j{i}": {"done": i == 5, "_t0": now + i} for i in range(ro.MAX_JOBS)})
    ro._new_job("s", "m", "t")
    assert dropped == ["j5"] and "j0" in ro._JOBS


def test_importing_again_updates_the_same_chat(monkeypatch, tmp_path):
    import asyncio
    import json
    import sqlite3
    import types
    db = tmp_path / "oc.db"
    with sqlite3.connect(db) as c:
        c.execute("create table session_v2 (id, title, time_created)")
        c.execute("create table session_message (session_id, seq, type, time_created, data)")
        for sid in ("ses_a", "ses_b"):
            c.execute("insert into session_v2 values (?,?,1)", (sid, sid))
            c.execute("insert into session_message values (?,1,'user',1,?)", (sid, json.dumps({"text": "hi"})))
    monkeypatch.setattr(ro, "OC_DB", db)
    monkeypatch.setattr(ro, "IMPORTED_CHATS", tmp_path / "chats.json")
    req = types.SimpleNamespace(headers={})
    assert asyncio.run(ro.opencode_conversations_import(req, {"all": True}))["count"] == 2
    with sqlite3.connect(db) as c:
        c.execute("insert into session_message values ('ses_a',2,'user',2,?)", (json.dumps({"text": "more"}),))
    out = asyncio.run(ro.opencode_conversations_import(req, {"ids": ["ses_a"]}))
    assert out["total"] == 2 and len(out["imported"][0]["messages"]) == 2
    assert len(asyncio.run(ro.opencode_conversation("ses_a"))["messages"]) == 2
