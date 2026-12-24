"""Ask Claude: Claude Code on this PC (with tool approvals on the watch), or the Claude-watch bridge
when one is configured.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import HTTPException

from server_config import CFG, NAME
from host_monitor import CLAUDE_CWD, clip, hub


# --------------------------------------------------------------------------- ask Claude


class Claude:
    """One Claude Code conversation on this server, driven from the watch."""

    def __init__(self) -> None:
        # Review START-02: only check that the SDK is installed; importing it (it bundles a whole CLI) cost
        # seconds before the agent could listen. The real import happens on the first Claude question.
        import importlib.util
        self.available = importlib.util.find_spec("claude_agent_sdk") is not None and bool(CFG.get("claude", True))
        self.client: Any = None
        self.entries: list[dict[str, Any]] = []
        self.status = "idle"
        self.perm: dict[str, Any] | None = None
        self.task: asyncio.Task[None] | None = None

    def _add(self, role: str, text: str) -> None:
        if text.strip():
            self.entries.append({"i": len(self.entries), "r": role, "x": text})

    async def ask(self, text: str, new: bool) -> None:
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

        if new and self.client:
            old, self.client, self.entries = self.client, None, []
            await old.disconnect()
        if self.client is None:
            options = ClaudeAgentOptions(
                cwd=CLAUDE_CWD,
                can_use_tool=self._can_use_tool,
                setting_sources=["user", "project", "local"],
                system_prompt={"type": "preset", "preset": "claude_code", "append": (
                    f"You are being driven from a smartwatch to look after the server '{NAME}'. "
                    "Keep replies short: lead with the result, no tables.")},
            )
            client = ClaudeSDKClient(options)
            await client.connect()  # kept only once connected: a failed start must not block the next question
            self.client = client
            self.task = asyncio.create_task(self._pump(client))
        self._add("u", text)
        self.status = "run"
        await self.client.query(text)
        await hub.bump(True)

    async def _pump(self, client: Any) -> None:
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

        try:
            async for msg in client.receive_messages():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, TextBlock):
                            self._add("a", block.text)
                        elif isinstance(block, ToolUseBlock):
                            self._add("t", summarize_tool(block.name, block.input))
                elif isinstance(msg, ResultMessage):
                    self.status = "err" if msg.is_error else "idle"
                await hub.bump(isinstance(msg, ResultMessage))
        except Exception as e:  # noqa: BLE001
            if self.client is client:
                self._add("e", f"Claude stopped: {e}")
        finally:
            if self.client is client:  # else a new conversation has already taken over
                self.status, self.client = "idle", None
                await hub.bump(True)

    async def _can_use_tool(self, tool: str, inp: dict[str, Any], ctx: Any) -> Any:
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.perm = {"x": summarize_tool(tool, inp), "d": clip(json.dumps(inp, indent=1), 1200), "fut": fut}
        self.status = "perm"
        await hub.bump(True)
        try:
            answer = await fut
        except asyncio.CancelledError:
            return PermissionResultDeny(message="Cancelled from the watch", interrupt=True)
        finally:
            self.perm, self.status = None, "run"
            await hub.bump(True)
        if answer.get("a") == "allow":
            return PermissionResultAllow()
        return PermissionResultDeny(message=answer.get("msg") or "Denied from the watch")

    def view(self, after: int) -> dict[str, Any]:
        return {"st": self.status, "m": [e for e in self.entries if e["i"] > after],
                "pm": {k: v for k, v in self.perm.items() if k != "fut"} if self.perm else None}

    async def snapshot(self, after: int) -> dict[str, Any]:
        return self.view(after)

    async def answer_perm(self, body: dict[str, Any]) -> None:
        if not self.perm or self.perm["fut"].done():
            raise HTTPException(409, "nothing pending")
        self.perm["fut"].set_result(body)

    async def stop(self) -> None:
        if self.client:
            await self.client.interrupt()


class BridgeClaude:
    """Back the native app's single 'Ask Claude' conversation with ONE session on the Claude-watch
    bridge (WSL), so the watch gets Claude Code even though this agent (SYSTEM) isn't logged in.
    The bridge already serves the watch's {st, m:[{i,r,x}], pm} shape, so it maps straight through."""

    available = True

    def __init__(self, url: str, token: str) -> None:
        from bridge_client import BridgeClient

        self.bridge = BridgeClient(url, token)
        self.sid: str | None = None
        self.status = "idle"
        self.perm: dict[str, Any] | None = None
        self._cwd = str(CFG.get("claude_bridge_cwd", "") or "")

    async def _json(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode() if body is not None else b""
        status, _ctype, out = await self.bridge.call(method, path, data)
        try:
            payload = json.loads(out or b"{}")
        except Exception:  # noqa: BLE001 - non-JSON error body
            payload = {}
        return status, payload

    async def _default_cwd(self) -> str:
        if self._cwd:
            return self._cwd
        _st, payload = await self._json("GET", "/v1/dirs")
        dirs = payload.get("d") or []
        self._cwd = dirs[0] if dirs else ""
        return self._cwd

    async def ask(self, text: str, new: bool) -> None:
        if new or not self.sid:
            cwd = await self._default_cwd()
            if not cwd:
                raise HTTPException(503, "No project folder is available on the Claude bridge")
            status, payload = await self._json("POST", "/v1/code", {"x": text, "cwd": cwd, "mode": "default"})
            if status >= 400 or not payload.get("id"):
                raise HTTPException(502, str(payload.get("detail") or "the Claude bridge could not start a session"))
            self.sid = payload["id"]
        else:
            status, payload = await self._json("POST", f"/v1/code/{self.sid}", {"x": text})
            if status >= 400:
                raise HTTPException(502, str(payload.get("detail") or "the Claude bridge rejected the message"))
        self.status = "run"
        await hub.bump(True)

    async def snapshot(self, after: int) -> dict[str, Any]:
        if not self.sid:
            self.status, self.perm = "idle", None
            return {"st": "idle", "m": [], "pm": None}
        q = f"after={after}&max=20000" if after >= 0 else "tail=200&max=20000"
        status, payload = await self._json("GET", f"/v1/code/{self.sid}?{q}")
        if status >= 400:
            return {"st": self.status, "m": [], "pm": None}
        self.status = str(payload.get("st") or "idle")
        self.perm = payload.get("pm")
        return {"st": self.status, "m": payload.get("m") or [], "pm": self.perm}

    async def answer_perm(self, body: dict[str, Any]) -> None:
        if not self.sid or not self.perm:
            raise HTTPException(409, "nothing pending")
        status, payload = await self._json("POST", f"/v1/code/{self.sid}/perm", body)
        if status >= 400:
            raise HTTPException(502, str(payload.get("detail") or "the Claude bridge rejected the answer"))

    async def stop(self) -> None:
        if self.sid:
            await self._json("POST", f"/v1/code/{self.sid}/stop")


def make_claude() -> Any:  # noqa: ANN401
    """Prefer Claude Code on this PC (claude = true + logged in); otherwise, if a Claude-watch
    bridge is configured, drive the watch's Ask Claude through it; otherwise it stays off."""
    local = Claude()
    if local.available:
        return local
    url = str(CFG.get("claude_bridge", "") or "")
    token = str(CFG.get("claude_bridge_token", "") or "")
    if url and token:
        return BridgeClaude(url, token)
    return local  # unavailable: the native app shows "off" with the install/bridge hint


def summarize_tool(name: str, inp: dict[str, Any]) -> str:
    for key in ("command", "file_path", "path", "pattern", "url", "description"):
        if isinstance(inp.get(key), str):
            return f"{name}: {clip(' '.join(inp[key].split()), 140)}"
    return name


claude = make_claude()


def build_bridge() -> Any:  # noqa: ANN401
    """Client to the Claude-watch bridge's encrypted API, so the web UI's Claude tab can show
    the same Claude Code sessions the watch does (the bridge is logged in; this agent isn't)."""
    url = str(CFG.get("claude_bridge", "") or "")
    token = str(CFG.get("claude_bridge_token", "") or "")
    if not url or not token:
        return None
    from bridge_client import BridgeClient

    return BridgeClient(url, token)


bridge_claude = build_bridge()
