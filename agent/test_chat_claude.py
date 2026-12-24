"""Claude chat per account (R8): basic has no tools, full waits for approval, a new level starts a fresh chat."""
import asyncio
import tempfile
from pathlib import Path

import chat_claude as cc


class FakeClient:
    def __init__(self, level, cwd, can_use):
        self.level, self.cwd, self.can_use, self.sent = level, cwd, can_use, []
    async def connect(self): pass
    async def disconnect(self): pass
    async def interrupt(self): pass
    async def query(self, t): self.sent.append(t)
    async def receive_messages(self):
        await asyncio.sleep(3600)
        yield None


def hub():
    return cc.ChatHub(Path(tempfile.mkdtemp()), lambda lv, cwd, cut: FakeClient(lv, cwd, cut))


def test_basic_gets_empty_folder_and_denies_tools():
    async def go():
        h = hub()
        c = h.get("ana", "basic", "/home/pc")
        assert c.cwd != "/home/pc" and Path(c.cwd).is_dir()
        await c.ask("hi")
        assert c.client.level == "basic" and c.client.sent == ["hi"] and c.view(-1)["m"][0]["x"] == "hi"
        r = await c._can_use_tool("Bash", {"command": "dir"})
        assert type(r).__name__ == "PermissionResultDeny"
        await c.reset()
    asyncio.run(go())


def test_full_waits_for_a_manager_and_lists_it():
    async def go():
        h = hub()
        c = h.get("ben", "full", "/home/pc")
        assert c.cwd == "/home/pc"
        t = asyncio.create_task(c._can_use_tool("Bash", {"command": "dir C:"}))
        await asyncio.sleep(0.05)
        assert h.waiting() == [{"who": "ben", "x": "Bash: dir C:", "d": "{'command': 'dir C:'}"}]
        assert c.view(-1)["st"] == "perm" and "fut" not in c.view(-1)["pm"]
        assert c.answer({"a": "allow"})
        assert type(await t).__name__ == "PermissionResultAllow" and not h.waiting()
        assert not c.answer({"a": "allow"})
    asyncio.run(go())


def test_level_change_starts_fresh():
    async def go():
        h = hub()
        a = h.get("cy", "basic", "/x")
        await a.ask("one")
        b = h.get("cy", "full", "/x")
        assert b is not a and b.entries == []
        await asyncio.sleep(0.05)
        assert a.entries == []
    asyncio.run(go())


def test_chat_survives_an_agent_restart(tmp_path):
    # 2026-11-24: the chat and Claude's session id are on disk; a new agent process shows the same chat and resumes
    store = tmp_path / ".chats" / "phone.json"
    made = []
    first = cc.Chat("phone", "full", str(tmp_path), lambda *a, **k: made.append(k), store)
    first._add("u", "hello")
    first._add("a", "hi there")
    first.sid, first.status = "sess-123", "run"
    first._save()                                       # the agent dies mid-answer here
    again = cc.Chat("phone", "full", str(tmp_path), lambda *a, **k: made.append(k) or FakeClient("full", "", None), store)
    assert [e["x"] for e in again.entries][:2] == ["hello", "hi there"]
    assert again.entries[-1]["r"] == "e" and again.sid == "sess-123"
    import asyncio
    asyncio.run(again.ask("and now?"))
    assert made[-1] == {"resume": "sess-123"}
    other = cc.Chat("phone", "basic", str(tmp_path), lambda *a, **k: None, store)   # another level: a fresh chat
    assert other.entries == [] and other.sid == ""


def test_two_tools_at_once_are_asked_one_after_the_other():
    async def go():
        c = hub().get("dee", "full", "/x")
        a = asyncio.create_task(c._can_use_tool("Bash", {"command": "one"}))
        b = asyncio.create_task(c._can_use_tool("Bash", {"command": "two"}))
        await asyncio.sleep(0.01)
        assert c.perm["x"] == "Bash: one" and c.answer({"a": "allow"})
        await asyncio.sleep(0.01)
        assert c.perm["x"] == "Bash: two" and c.answer({"a": "deny"})
        assert [type(x).__name__ for x in await asyncio.gather(a, b)] == ["PermissionResultAllow", "PermissionResultDeny"]
    asyncio.run(go())


def test_reset_while_a_question_waits_leaves_the_chat_idle():
    async def go():
        c = hub().get("eli", "full", "/x")
        waits = [asyncio.create_task(c._can_use_tool("Bash", {"command": x})) for x in ("one", "two")]
        await asyncio.sleep(0.01)
        await c.reset()
        assert [type(x).__name__ for x in await asyncio.wait_for(asyncio.gather(*waits), 2)] == ["PermissionResultDeny"] * 2
        assert c.status == "idle" and c.perm is None
    asyncio.run(go())


def test_a_failed_connection_is_tried_again():
    class Broken(FakeClient):
        async def connect(self): raise OSError("claude is not installed")

    async def go():
        made = [Broken, FakeClient]
        c = cc.ChatHub(Path(tempfile.mkdtemp()), lambda lv, cwd, cut: made.pop(0)(lv, cwd, cut)).get("fay", "full", "/x")
        try:
            await c.ask("hi")
        except OSError:
            pass
        await c.ask("hi again")
        assert c.client.sent == ["hi again"]
        await c.reset()
    asyncio.run(go())
