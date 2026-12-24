"""Extra machines for heavy AI work (see compute.py): the owner's phone/watch (a manager device) adds the gaming PC,
checks it, wakes it and tries a prompt. Accounts do not see this yet; their switches come with the permission rework."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException

from smart import compute
from server_app import app, manager_auth


def _node(nid: str) -> str:
    if nid not in compute.state["nodes"]:
        raise HTTPException(404, "no such machine")
    return nid


@app.get("/v1/compute", dependencies=[Depends(manager_auth)])
async def compute_list() -> Any:  # noqa: ANN401
    """The machines, with whether each answers right now."""
    nodes = compute.nodes()
    sts = await asyncio.gather(*[asyncio.to_thread(compute.status, k) for k in nodes])
    return {"auto_wake": compute.state["auto_wake"], "nodes": [{"id": k, **v, **s} for (k, v), s in zip(nodes.items(), sts)]}


@app.get("/v1/compute/summary", dependencies=[Depends(manager_auth)])
async def compute_summary() -> Any:  # noqa: ANN401
    """One overview card: machine / feature counts and what can run where."""
    out = compute.summary()
    return {**out, "can_do": {name: compute.can_do(name) for name in compute.FEATURES}}


@app.post("/v1/compute/nodes", dependencies=[Depends(manager_auth)])
async def compute_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return {"node": compute.save(body)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.delete("/v1/compute/nodes/{nid}", dependencies=[Depends(manager_auth)])
async def compute_delete(nid: str) -> Any:  # noqa: ANN401
    if not compute.remove(nid):
        raise HTTPException(404, "no such machine")
    return {"ok": True}


@app.post("/v1/compute/auto-wake", dependencies=[Depends(manager_auth)])
async def compute_auto_wake(body: dict[str, Any]) -> Any:  # noqa: ANN401
    compute.set_auto_wake(bool(body.get("on")))
    return {"auto_wake": compute.state["auto_wake"]}


@app.post("/v1/compute/nodes/{nid}/wake", dependencies=[Depends(manager_auth)])
async def compute_wake(nid: str) -> Any:  # noqa: ANN401
    if not await asyncio.to_thread(compute.wake, _node(nid)):
        raise HTTPException(409, "this machine has no MAC address set, or the packet could not be sent")
    return {"sent": True}


@app.post("/v1/compute/nodes/{nid}/ask", dependencies=[Depends(manager_auth)])
async def compute_ask(nid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Try a prompt on one machine (a quick way to check the model answers)."""
    text = str(body.get("prompt", "")).strip()[:4000]
    if not text:
        raise HTTPException(400, "type a prompt")
    try:
        reply = await asyncio.to_thread(compute.chat, _node(nid), [{"role": "user", "content": text}], str(body.get("model", "")), 400, 180)
    except Exception as e:  # noqa: BLE001 - any failure of the other machine is reported, not raised
        raise HTTPException(502, f"the machine did not answer ({e})") from None
    return {"reply": reply}


@app.get("/v1/ai/features", dependencies=[Depends(manager_auth)])
async def ai_features() -> Any:  # noqa: ANN401
    """Which optional AI features are on, and where each one runs (auto = the big PC when it answers, else this server)."""
    import smart
    return {"features": compute.features(), "server_model": bool(smart.ai.server_node()), "stt_command": bool(smart.STT_CFG.get("command")),
            "tts_command": bool(smart.TTS_CFG.get("command"))}


@app.post("/v1/ai/features/{name}", dependencies=[Depends(manager_auth)])
async def ai_feature_set(name: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return {"feature": compute.set_feature(name, body.get("on"), body.get("where"), body.get("model"))}
    except KeyError:
        raise HTTPException(404, "no such feature") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
