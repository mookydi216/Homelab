"""The DNS blocker (R14): the phone's VPN screen sends its DNS questions to /v1/dns; managers see the numbers and
edit the allow / deny lists. See dnsfilter.py."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import dnsfilter
from server_app import app, auth, manager_auth
from server_config import CFG, CONFIG_PATH

_cfg: dict[str, Any] = {**(CFG.get("dns") or {})}
dns = dnsfilter.DnsFilter(CONFIG_PATH.parent / "dns", lists=_cfg.get("lists"), upstream=str(_cfg.get("upstream", "1.1.1.1")),
                          enabled=bool(_cfg.get("enabled", True)))
_updating = threading.Lock()
_last_update = 0.0


def _refresh_soon() -> None:
    """Fetch the block lists in the background: when there are none yet, and then about once a day."""
    global _last_update
    wait = 86400 if dns.blocked else 60      # none yet (no internet at first start): not again with every single question
    if time.time() - _last_update < wait or not dns.lists or not _updating.acquire(blocking=False):
        return
    _last_update = time.time()

    def work() -> None:
        try:
            dns.update_lists()
        finally:
            _updating.release()
    threading.Thread(target=work, daemon=True).start()


@app.post("/v1/dns", dependencies=[Depends(auth)])
async def dns_query(request: Request) -> Any:  # noqa: ANN401
    """A raw DNS query in, the raw answer out."""
    query = await request.body()
    if len(query) > 1500:
        raise HTTPException(400, "not a DNS query")
    _refresh_soon()
    answer = await asyncio.to_thread(dns.answer, query)
    if answer is None:
        raise HTTPException(502, "no answer")
    return Response(answer, media_type="application/dns-message")


@app.get("/v1/manager/dns", dependencies=[Depends(manager_auth)])
async def dns_state() -> Any:  # noqa: ANN401
    return {**dns.summary(), "updating": _updating.locked(),
            "rate_h": dns.rate(), "blocked_pct": dns.percent_blocked()}


@app.get("/v1/manager/dns/check", dependencies=[Depends(manager_auth)])
async def dns_check(domain: str = "") -> Any:  # noqa: ANN401
    """Explain whether a domain would be blocked and why (a settings test box)."""
    try:
        return dns.check(domain)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/manager/dns", dependencies=[Depends(manager_auth)])
async def dns_change(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{enabled?, update?, allow?: {domain, add}, deny?: {domain, add}}"""
    if "enabled" in body:
        dns.enabled = bool(body["enabled"])
    for kind in ("allow", "deny"):
        item = body.get(kind)
        if isinstance(item, dict):
            try:
                dns.edit(kind, str(item.get("domain", "")), bool(item.get("add", True)))
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
    if body.get("update"):
        global _last_update
        _last_update = 0.0
        _refresh_soon()
    return {**dns.summary(), "updating": _updating.locked()}
