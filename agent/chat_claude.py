"""Claude chat for people of this homelab (R8): one conversation per account, at the level the account has.

* basic (`ai`): plain chat. No tools at all, an empty working folder, no user settings - Claude can only talk.
* full (`ai_full`, and the owner): Claude Code with its tools on this PC. Every tool use waits for a manager's
  OK (the owner answers their own; for an account the manager answers from the phone or the web UI).

The Claude Agent SDK client is made by `factory` so tests can swap it for a fake.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any, Callable

MAX_ENTRIES = 400
BASIC_PROMPT = ("You are a helpful assistant in a private home server's chat. You have no access to any computer, "
                "file or tool - only talk. Keep answers clear and short.")
FULL_PROMPT = ("You are helping a person of this home server. Keep replies short: lead with the result, no tables. "
               # 2026-11-30: the owner downloads results from the chat
               f"To give the owner a file (photo, document, APK, zip), run `{Path.home()}/.local/bin/send-to-phone /full/path` in the shell; "
               "it appears in the chat with a Download button.")


def summarize(name: str, inp: dict[str, Any]) -> str:
    for key in ("command", "file_path", "path", "pattern", "url", "description"):
        if isinstance(inp.get(key), str):
            return f"{name}: {' '.join(inp[key].split())[:140]}"
    return name


def default_factory(level: str, cwd: str, can_use_tool: Callable[..., Any], resume: str | None = None) -> Any:  # noqa: ANN401
    """`resume`: Claude's own session id - the conversation goes on after an agent restart (2026-11-24)."""
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

    if level == "basic":
        opts = ClaudeAgentOptions(cwd=cwd, tools=[], allowed_tools=[], setting_sources=[], can_use_tool=can_use_tool,
                                  system_prompt=BASIC_PROMPT, max_turns=8, resume=resume)
    else:
        opts = ClaudeAgentOptions(cwd=cwd, can_use_tool=can_use_tool, setting_sources=["user", "project", "local"],
                                  system_prompt={"type": "preset", "preset": "claude_code", "append": FULL_PROMPT},
                                  resume=resume)
    return ClaudeSDKClient(opts)


def _safe(who: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in who)[:64]


class Chat:
    """One person's conversation."""

    def __init__(self, who: str, level: str, cwd: str, factory: Callable[..., Any], store: Path | None = None) -> None:
        self.who, self.level, self.cwd, self.factory = who, level, cwd, factory
        self.client: Any = None
        self.entries: list[dict[str, Any]] = []
        self.status = "idle"
        self.perm: dict[str, Any] | None = None
        self.task: asyncio.Task[None] | None = None
        self._asking = asyncio.Lock()
        self._epoch = 0                   # goes up with every reset
        # 2026-11-24 (owner: "make sure sessions started through the Homelab app's Claude stay, even with an agent
        # reset"): the chat and Claude's session id are kept on disk, so after a restart the app shows the same chat
        # and the next question resumes the same Claude conversation (context and all).
        self.store, self.sid = store, ""
        self._load()

    def _load(self) -> None:
        if self.store is None:
            return
        try:
            d = json.loads(self.store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if d.get("level") != self.level:
            return
        self.entries, self.sid = list(d.get("entries") or [])[-MAX_ENTRIES:], str(d.get("sid") or "")
        if d.get("status") in ("run", "perm"):
            self._add("e", "The server restarted while Claude was answering. Ask again - the conversation is kept.")

    def _save(self) -> None:
        if self.store is None:
            return
        try:
            self.store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store.with_suffix(".tmp")
            tmp.write_text(json.dumps({"level": self.level, "sid": self.sid, "status": self.status,
                                       "entries": self.entries}), encoding="utf-8")
            tmp.replace(self.store)
        except OSError:
            pass

    def _add(self, role: str, text: str) -> None:
        if text.strip():
            self.entries.append({"i": (self.entries[-1]["i"] + 1) if self.entries else 0, "r": role, "x": text})
            del self.entries[:-MAX_ENTRIES]
            self._save()

    async def ask(self, text: str, new: bool = False) -> None:
        if new:
            await self.reset()
        if self.client is None:
            extra = {"resume": self.sid} if self.sid else {}
            client = self.client = self.factory(self.level, self.cwd, self._can_use_tool, **extra)
            try:
                await client.connect()
            except BaseException:
                if self.client is client:     # never connected: the next question must start a new one
                    self.client = None
                raise
            self.task = asyncio.create_task(self._pump(client))
        self._add("u", text)
        self.status = "run"
        await self.client.query(text)

    async def reset(self) -> None:
        client, self.client, self.entries, self.status = self.client, None, [], "idle"
        self.sid = ""
        self._epoch += 1
        self._save()
        if self.perm and not self.perm["fut"].done():
            self.perm["fut"].cancel()
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def _pump(self, client: Any) -> None:  # noqa: ANN401
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

        try:
            async for msg in client.receive_messages():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            self._add("a", block.text)
                        elif isinstance(block, ToolUseBlock):
                            self._add("t", summarize(block.name, block.input))
                elif isinstance(msg, ResultMessage):
                    self.status = "err" if msg.is_error else "idle"
                    self.sid = str(getattr(msg, "session_id", "") or self.sid)
                    self._save()
        except Exception as e:  # noqa: BLE001
            self._add("e", f"Claude stopped: {e}")
        finally:
            if self.client is client:
                self.status, self.client = "idle", None

    async def _can_use_tool(self, tool: str, inp: dict[str, Any], _ctx: Any = None) -> Any:  # noqa: ANN401
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if self.level == "basic":
            return PermissionResultDeny(message="This chat has no tools.")
        epoch = self._epoch
        async with self._asking:          # Claude may ask for several tools at once: one question at a time
            if epoch != self._epoch:
                return PermissionResultDeny(message="Cancelled", interrupt=True)
            fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self.perm = {"x": summarize(tool, inp), "d": str(inp)[:1200], "fut": fut}
            self.status = "perm"
            try:
                answer = await fut
            except asyncio.CancelledError:
                return PermissionResultDeny(message="Cancelled", interrupt=True)
            finally:
                self.perm = None
                if epoch == self._epoch:  # a chat that was reset meanwhile stays idle
                    self.status = "run"
        if answer.get("a") == "allow":
            return PermissionResultAllow()
        return PermissionResultDeny(message=answer.get("msg") or "Denied")

    def view(self, after: int) -> dict[str, Any]:
        return {"st": self.status, "level": self.level, "m": [e for e in self.entries if e["i"] > after],
                "pm": {k: v for k, v in self.perm.items() if k != "fut"} if self.perm else None}

    def answer(self, body: dict[str, Any]) -> bool:
        if not self.perm or self.perm["fut"].done():
            return False
        self.perm["fut"].set_result({"a": "allow" if body.get("a") == "allow" else "deny", "msg": str(body.get("msg") or "")[:200]})
        return True

    async def stop(self) -> None:
        if self.client is not None:
            await self.client.interrupt()


class ChatHub:
    """All conversations, by who is talking. A new level (the manager changed the switches) starts a fresh chat."""

    def __init__(self, base: Path, factory: Callable[..., Any] = default_factory) -> None:
        self.base, self.factory = base, factory
        self.chats: dict[str, Chat] = {}

    def get(self, who: str, level: str, full_cwd: str) -> Chat:
        chat = self.chats.get(who)
        if chat is None or chat.level != level:
            if chat is not None:
                asyncio.get_running_loop().create_task(chat.reset())
            cwd = full_cwd if level == "full" else self._empty_dir(who)
            chat = self.chats[who] = Chat(who, level, cwd, self.factory, self.base / ".chats" / f"{_safe(who) or '_'}.json")
        return chat

    def _empty_dir(self, who: str) -> str:
        d = self.base / _safe(who)
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    def waiting(self) -> list[dict[str, Any]]:
        """Tool requests waiting for a manager, for the alert list and the manager screen."""
        return [{"who": c.who, "x": c.perm["x"], "d": c.perm["d"]} for c in self.chats.values() if c.perm]


def temp_base() -> Path:
    return Path(tempfile.mkdtemp(prefix="homelab-chat-"))
