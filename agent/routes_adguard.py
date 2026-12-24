"""AdGuard Home's controls from the phone, on the "Ad blocking" screen next to the Homelab's own phone ad blocker
(dns_dash.AdGuard does the talking; the overview stays at GET /v1/dns/stats). Manager devices only.

  GET  /v1/adguard/status                        {version, running, protection, paused_ms, safe_search, parental, safe_browsing,
                                                  filtering, filter_lists, custom_rules, dns_addresses, ...}
  POST /v1/adguard/protection {on, minutes?}     on/off; off with minutes = pause, back on by itself
  GET  /v1/adguard/querylog?limit=&client=&blocked=0|1&search=&older_than=
                                                 {entries: [{time, domain, type, client, client_name, blocked, reason, rule, ms, upstream}], oldest}
  POST /v1/adguard/setting/{safe_search|parental|safe_browsing} {on}
  GET  /v1/adguard/filters                       {enabled, interval_h, lists: [{id, name, url, enabled, rules, updated, allowlist}], rules: [...]}
  POST /v1/adguard/filters {url, name?, allowlist?}       add a block list
  POST /v1/adguard/filters/enable {url, on}      POST /v1/adguard/filters/remove {url}      POST /v1/adguard/filters/update
  GET  /v1/adguard/rules  {rules}                POST /v1/adguard/rules {rule}   POST /v1/adguard/rules/remove {rule}
  POST /v1/adguard/domain {domain, action: allow|block|clear}   (a query-log row's Allow / Block)
  For server-driven screens (their row buttons can only fill the path, not the body):
  POST /v1/adguard/domain/{domain}/{allow|block|clear}    POST /v1/adguard/filters/{id}/{on|off|remove}
  POST /v1/adguard/rules/{rid}/remove   (rid = the `id` of a row in GET /v1/adguard/rules `items`)
  GET  /v1/adguard/clients                       {clients: [{name, ids, ...}], auto: [{name, ip, source}]}
  GET  /v1/adblock                               both blockers on one screen: {homelab: <the phone ad blocker's numbers>,
                                                  adguard: <overview> | null, adguard_error}
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from fastapi import Depends, HTTPException

import dns_dash
from integrations import short_error
from routes_dns import dns as homelab_dns
from server_app import app, manager_auth
from smart import integrations


def _ag() -> dns_dash.AdGuard:
    c = integrations.get("dns")
    if not c or c.get("flavor") != "adguard":
        raise HTTPException(409, "AdGuard Home is not connected yet (Server > Integrations > Pi-hole / AdGuard, flavor adguard)")
    return dns_dash.make(c)  # type: ignore[return-value]


async def _call(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except HTTPException:
        raise
    except KeyError:
        raise HTTPException(404, "not found") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "AdGuard: " + short_error(e)) from None


@app.get("/v1/adblock", dependencies=[Depends(manager_auth)])
async def adblock_both() -> Any:  # noqa: ANN401
    s = homelab_dns.summary()
    out: dict[str, Any] = {"homelab": {k: v for k, v in s.items() if k not in ("allow", "deny")}, "adguard": None, "adguard_error": ""}
    try:
        out["adguard"] = await asyncio.to_thread(_ag().overview)
    except HTTPException as e:
        out["adguard_error"] = str(e.detail)
    except Exception as e:  # noqa: BLE001
        out["adguard_error"] = short_error(e)
    return out


@app.get("/v1/adguard/status", dependencies=[Depends(manager_auth)])
async def adguard_status() -> Any:  # noqa: ANN401
    return await _call(_ag().status)


@app.post("/v1/adguard/protection", dependencies=[Depends(manager_auth)])
async def adguard_protection(body: dict[str, Any]) -> Any:  # noqa: ANN401
    await _call(_ag().set_blocking, bool(body.get("on")), int(body.get("minutes") or 0))
    return await _call(_ag().status)


@app.get("/v1/adguard/querylog", dependencies=[Depends(manager_auth)])
async def adguard_querylog(limit: int = 50, client: str = "", blocked: str = "", search: str = "", older_than: str = "") -> Any:  # noqa: ANN401
    flag = None if blocked == "" else blocked.lower() in ("1", "true", "yes")
    return await _call(_ag().querylog, limit, client, flag, search, older_than)


@app.post("/v1/adguard/setting/{feature}", dependencies=[Depends(manager_auth)])
async def adguard_setting(feature: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    await _call(_ag().set_feature, feature, bool(body.get("on")))
    return await _call(_ag().status)


@app.get("/v1/adguard/filters", dependencies=[Depends(manager_auth)])
async def adguard_filters() -> Any:  # noqa: ANN401
    return await _call(_ag().filters)


@app.post("/v1/adguard/filters", dependencies=[Depends(manager_auth)])
async def adguard_filter_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    await _call(_ag().filter_add, str(body.get("url", "")), str(body.get("name", "")), bool(body.get("allowlist")))
    return await _call(_ag().filters)


@app.post("/v1/adguard/filters/enable", dependencies=[Depends(manager_auth)])
async def adguard_filter_enable(body: dict[str, Any]) -> Any:  # noqa: ANN401
    await _call(_ag().filter_enable, str(body.get("url", "")), bool(body.get("on")))
    return await _call(_ag().filters)


@app.post("/v1/adguard/filters/remove", dependencies=[Depends(manager_auth)])
async def adguard_filter_remove(body: dict[str, Any]) -> Any:  # noqa: ANN401
    await _call(_ag().filter_remove, str(body.get("url", "")))
    return await _call(_ag().filters)


@app.post("/v1/adguard/filters/update", dependencies=[Depends(manager_auth)])
async def adguard_filters_update() -> Any:  # noqa: ANN401
    return await _call(_ag().filters_update)


def _rid(rule: str) -> str:
    return hashlib.sha1(rule.encode()).hexdigest()[:10]  # noqa: S324 - a row id, not security


@app.get("/v1/adguard/rules", dependencies=[Depends(manager_auth)])
async def adguard_rules() -> Any:  # noqa: ANN401
    rules = (await _call(_ag().filters))["rules"]
    return {"rules": rules, "items": [{"id": _rid(r), "rule": r} for r in rules]}


@app.post("/v1/adguard/rules/{rid}/remove", dependencies=[Depends(manager_auth)])
async def adguard_rule_remove_by_id(rid: str) -> Any:  # noqa: ANN401
    rules = (await _call(_ag().filters))["rules"]
    rule = next((r for r in rules if _rid(r) == rid), None)
    if rule is None:
        raise HTTPException(404, "no such rule")
    return {"rules": await _call(_ag().rule_remove, rule)}


@app.post("/v1/adguard/rules", dependencies=[Depends(manager_auth)])
async def adguard_rule_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return {"rules": await _call(_ag().rule_add, str(body.get("rule", "")))}


@app.post("/v1/adguard/rules/remove", dependencies=[Depends(manager_auth)])
async def adguard_rule_remove(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return {"rules": await _call(_ag().rule_remove, str(body.get("rule", "")))}


@app.post("/v1/adguard/domain", dependencies=[Depends(manager_auth)])
async def adguard_domain(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return {"rules": await _call(_ag().domain, str(body.get("domain", "")), str(body.get("action", "")))}


@app.post("/v1/adguard/domain/{domain}/{action}", dependencies=[Depends(manager_auth)])
async def adguard_domain_path(domain: str, action: str) -> Any:  # noqa: ANN401
    return {"rules": await _call(_ag().domain, domain, action)}


@app.post("/v1/adguard/filters/{fid}/{verb}", dependencies=[Depends(manager_auth)])
async def adguard_filter_by_id(fid: int, verb: str) -> Any:  # noqa: ANN401
    lists = (await _call(_ag().filters))["lists"]
    hit = next((x for x in lists if x["id"] == fid), None)
    if hit is None:
        raise HTTPException(404, "no such block list")
    if verb in ("on", "off"):
        await _call(_ag().filter_enable, hit["url"], verb == "on")
    elif verb == "remove":
        await _call(_ag().filter_remove, hit["url"])
    else:
        raise HTTPException(404, "on, off or remove")
    return await _call(_ag().filters)


@app.get("/v1/adguard/clients", dependencies=[Depends(manager_auth)])
async def adguard_clients() -> Any:  # noqa: ANN401
    return await _call(_ag().clients)
