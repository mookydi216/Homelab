"""Pi-hole (v6 and v5) and AdGuard Home: one dashboard shape for blocked domains, query load and cache efficiency.
AdGuard Home also gets its controls: protection and pause, query log, safe search / parental / safe browsing, block
lists, custom rules, clients, and allow / block of one domain (routes_adguard.py)."""

from __future__ import annotations

import re
import urllib.error
import urllib.parse
from typing import Any

from integrations import Http, basic


def block_pct(overview: dict[str, Any]) -> float:
    """A safe blocked percentage from either dashboard's overview shape (0.0 when there are no queries)."""
    try:
        total, blocked = int(overview.get("queries", 0)), int(overview.get("blocked", 0))
    except (TypeError, ValueError):
        return 0.0
    return round(100 * blocked / total, 1) if total > 0 else 0.0


def summary_line(overview: dict[str, Any]) -> str:
    """One-line text for a watch glance / notification: 'Blocked 34% (1,234 of 3,456 queries)'."""
    try:
        total, blocked = int(overview.get("queries", 0)), int(overview.get("blocked", 0))
    except (TypeError, ValueError):
        total, blocked = 0, 0
    pct = block_pct(overview)
    pct_text = f"{pct:g}"  # 34.0 -> "34", 34.4 -> "34.4"
    on = overview.get("enabled")
    state = "" if on is None else (" · on" if on else " · paused")
    return f"Blocked {pct_text}% ({blocked:,} of {total:,} queries){state}"


def top_line(rows: Any, n: int = 3) -> str:
    """A compact one-line list of the top domains and counts, e.g. 'ads.example.com 120, cdn.x.io 88'."""
    return ", ".join(f"{r.get('domain', '?')} {int(r.get('count', 0)):,}" for r in (rows or [])[: max(1, int(n))])


def _top(d: Any, n: int = 8) -> list[dict[str, Any]]:  # noqa: ANN401
    """{"domain": count} / [{"domain": count}] / [{"domain","count"}] -> [{"domain","count"}]"""
    rows: list[tuple[str, int]] = []
    if isinstance(d, dict):
        rows = [(k, int(v)) for k, v in d.items()]
    elif isinstance(d, list):
        for e in d:
            if isinstance(e, dict) and "domain" in e:
                rows.append((e["domain"], int(e.get("count", 0))))
            elif isinstance(e, dict) and len(e) == 1:
                k, v = next(iter(e.items()))
                rows.append((k, int(v)))
    return [{"domain": k, "count": v} for k, v in sorted(rows, key=lambda x: -x[1])[:n]]


class PiHole:
    flavor = "pihole"

    def __init__(self, url: str, password: str, http: Http | None = None) -> None:
        self.http, self.pw, self.sid = http or Http(url), password, ""

    def _v6(self, path: str, body: Any = None, method: str | None = None) -> Any:  # noqa: ANN401
        kept = bool(self.sid)
        if not self.sid and self.pw:
            self.sid = self.http.call("/api/auth", {"password": self.pw}).get("session", {}).get("sid", "")
        h = {"sid": self.sid} if self.sid else {}
        try:
            return self.http.call(path, body, method, h)
        except Exception as e:
            self.sid = ""
            if kept and isinstance(e, urllib.error.HTTPError) and e.code == 401:   # the session from last time ran out
                return self._v6(path, body, method)
            raise

    def overview(self) -> dict[str, Any]:
        try:
            s = self._v6("/api/stats/summary")
        except Exception as e6:  # noqa: BLE001
            try:
                return self._v5()
            except Exception:  # noqa: BLE001
                raise e6 from None
        q, g = s.get("queries", {}), s.get("gravity", {})
        cached, fwd = q.get("cached", 0), q.get("forwarded", 0)
        out = {"flavor": "pihole", "queries": q.get("total", 0), "blocked": q.get("blocked", 0), "percent": round(q.get("percent_blocked", 0), 1),
               "blocklist": g.get("domains_being_blocked", 0), "clients": (s.get("clients") or {}).get("active", 0),
               "cache": {"hit_pct": round(100 * cached / (cached + fwd), 1) if cached + fwd else None}}
        for key, path in (("top_blocked", "/api/stats/top_domains?blocked=true&count=8"), ("top_queried", "/api/stats/top_domains?count=8")):
            try:
                out[key] = _top((self._v6(path) or {}).get("domains", []))
            except Exception:  # noqa: BLE001
                out[key] = []
        try:
            m = (self._v6("/api/info/metrics") or {}).get("dns", {}).get("cache", {})
            out["cache"].update(size=m.get("size"), evicted=m.get("evicted"), inserted=m.get("inserted"))
        except Exception:  # noqa: BLE001
            pass
        try:
            out["enabled"] = (self._v6("/api/dns/blocking") or {}).get("blocking") == "enabled"
        except Exception:  # noqa: BLE001
            out["enabled"] = None
        return out

    def _v5(self) -> dict[str, Any]:
        s = self.http.call("/admin/api.php?summaryRaw" + (f"&auth={self.pw}" if self.pw else ""))
        top = self.http.call("/admin/api.php?topItems=8" + (f"&auth={self.pw}" if self.pw else ""))
        cached, fwd = s.get("queries_cached", 0), s.get("queries_forwarded", 0)
        return {"flavor": "pihole", "queries": s.get("dns_queries_today", 0), "blocked": s.get("ads_blocked_today", 0),
                "percent": round(s.get("ads_percentage_today", 0), 1), "blocklist": s.get("domains_being_blocked", 0),
                "clients": s.get("unique_clients", 0), "enabled": s.get("status") == "enabled",
                "cache": {"hit_pct": round(100 * cached / (cached + fwd), 1) if cached + fwd else None},
                "top_blocked": _top(top.get("top_ads", {})), "top_queried": _top(top.get("top_queries", {}))}

    def set_blocking(self, on: bool, minutes: int = 0) -> None:
        self._v6("/api/dns/blocking", {"blocking": bool(on), "timer": minutes * 60 if (not on and minutes) else None}, "POST")


class AdGuard:
    flavor = "adguard"

    def __init__(self, url: str, user: str, password: str, http: Http | None = None) -> None:
        self.http = http or Http(url, basic(user, password))

    def overview(self) -> dict[str, Any]:
        s = self.http.call("/control/stats")
        st = self.http.call("/control/status")
        total, blocked = s.get("num_dns_queries", 0), s.get("num_blocked_filtering", 0)
        cache = {"hit_pct": None, "avg_ms": round(1000 * s.get("avg_processing_time", 0), 1)}
        try:
            info = self.http.call("/control/dns_info")
            cache.update(enabled=bool(info.get("cache_size")), size=info.get("cache_size"))
        except Exception:  # noqa: BLE001
            pass
        return {"flavor": "adguard", "queries": total, "blocked": blocked, "percent": round(100 * blocked / total, 1) if total else 0,
                "blocklist": None, "clients": len(s.get("top_clients", []) or []), "enabled": bool(st.get("protection_enabled")),
                "cache": cache, "top_blocked": _top(s.get("top_blocked_domains", [])), "top_queried": _top(s.get("top_queried_domains", [])),
                "hourly": s.get("dns_queries", [])[-24:]}

    def set_blocking(self, on: bool, minutes: int = 0) -> None:
        body: dict[str, Any] = {"enabled": bool(on)}
        if not on and minutes:
            body["duration"] = minutes * 60_000
        self.http.call("/control/protection", body, "POST")

    # ---- the controls the phone's "Ad blocking" screen shows (AdGuard Home /control API) ----
    def status(self) -> dict[str, Any]:
        st = self.http.call("/control/status")
        out = {"version": st.get("version", ""), "running": bool(st.get("running", True)), "protection": bool(st.get("protection_enabled")),
               "paused_ms": st.get("protection_disabled_duration") or 0, "dns_addresses": st.get("dns_addresses") or [],
               "dns_port": st.get("dns_port"), "http_port": st.get("http_port")}
        for key, path in (("safe_search", "/control/safesearch/status"), ("parental", "/control/parental/status"),
                          ("safe_browsing", "/control/safebrowsing/status")):
            try:
                out[key] = bool((self.http.call(path) or {}).get("enabled"))
            except Exception:  # noqa: BLE001
                out[key] = None
        try:
            f = self.http.call("/control/filtering/status")
            out["filtering"] = bool(f.get("enabled"))
            out["filter_lists"] = len(f.get("filters") or [])
            out["custom_rules"] = len([r for r in (f.get("user_rules") or []) if r.strip()])
        except Exception:  # noqa: BLE001
            pass
        return out

    def querylog(self, limit: int = 50, client: str = "", blocked: bool | None = None, search: str = "", older_than: str = "") -> dict[str, Any]:
        q: dict[str, Any] = {"limit": max(1, min(int(limit), 500))}
        if search or client:
            q["search"] = search or client
        if blocked is True:
            q["response_status"] = "blocked"
        elif blocked is False:
            q["response_status"] = "processed"
        if older_than:
            q["older_than"] = older_than
        raw = self.http.call("/control/querylog?" + urllib.parse.urlencode(q))
        rows = []
        for e in raw.get("data") or []:
            info = e.get("client_info") or {}
            reason = str(e.get("reason", ""))
            row = {"time": e.get("time", ""), "domain": (e.get("question") or {}).get("name", "").rstrip("."),
                   "type": (e.get("question") or {}).get("type", ""), "client": e.get("client", ""), "client_name": info.get("name", ""),
                   "blocked": reason in BLOCK_REASONS, "reason": reason,
                   "rule": ((e.get("rules") or [{}])[0] or {}).get("text", "") or e.get("rule", ""),
                   "ms": round(float(e.get("elapsedMs") or 0), 1), "upstream": e.get("upstream", ""), "status": e.get("status", "")}
            if client and client not in (row["client"], row["client_name"]):
                continue
            rows.append(row)
        return {"entries": rows, "oldest": raw.get("oldest", "")}

    def set_feature(self, feature: str, on: bool) -> None:
        """safe_search | parental | safe_browsing"""
        if feature == "safe_search":
            try:
                cur = self.http.call("/control/safesearch/status") or {}
                self.http.call("/control/safesearch/settings", {**cur, "enabled": bool(on)}, "PUT")
                return
            except Exception:  # noqa: BLE001 - older AdGuard Home: enable/disable endpoints
                pass
            self.http.call(f"/control/safesearch/{'enable' if on else 'disable'}", {}, "POST")
        elif feature == "parental":
            self.http.call(f"/control/parental/{'enable' if on else 'disable'}", {}, "POST")
        elif feature == "safe_browsing":
            self.http.call(f"/control/safebrowsing/{'enable' if on else 'disable'}", {}, "POST")
        else:
            raise ValueError("unknown setting")

    def filters(self) -> dict[str, Any]:
        f = self.http.call("/control/filtering/status")
        lists = [{"id": x.get("id"), "name": x.get("name", ""), "url": x.get("url", ""), "enabled": bool(x.get("enabled")),
                  "rules": x.get("rules_count", 0), "updated": x.get("last_updated", ""), "allowlist": allow}
                 for key, allow in (("filters", False), ("whitelist_filters", True)) for x in f.get(key) or []]
        return {"enabled": bool(f.get("enabled")), "interval_h": f.get("interval"), "lists": lists,
                "rules": [r for r in (f.get("user_rules") or []) if r.strip()]}

    def _list(self, url: str) -> dict[str, Any]:
        hit = next((x for x in self.filters()["lists"] if x["url"] == url), None)
        if hit is None:
            raise KeyError(url)
        return hit

    def filter_enable(self, url: str, on: bool) -> None:
        x = self._list(url)
        self.http.call("/control/filtering/set_url", {"url": url, "whitelist": x["allowlist"],
                                                       "data": {"name": x["name"], "url": url, "enabled": bool(on)}}, "POST")

    def filter_add(self, url: str, name: str = "", allowlist: bool = False) -> None:
        u = urllib.parse.urlparse(url.strip())
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("a block list address starts with http:// or https://")
        self.http.call("/control/filtering/add_url", {"name": name.strip() or u.hostname, "url": url.strip(), "whitelist": bool(allowlist)}, "POST")

    def filter_remove(self, url: str) -> None:
        x = self._list(url)
        self.http.call("/control/filtering/remove_url", {"url": url, "whitelist": x["allowlist"]}, "POST")

    def filters_update(self) -> dict[str, Any]:
        out = self.http.call("/control/filtering/refresh", {"whitelist": False}, "POST") or {}
        return {"updated": out.get("updated", 0)}

    def _set_rules(self, rules: list[str]) -> None:
        self.http.call("/control/filtering/set_rules", {"rules": rules}, "POST")

    def rule_add(self, rule: str) -> list[str]:
        rule = rule.strip()
        if not rule or "\n" in rule:
            raise ValueError("one rule, e.g. ||ads.example.com^ or @@||good.example.com^")
        rules = self.filters()["rules"]
        if rule not in rules:
            rules.append(rule)
            self._set_rules(rules)
        return rules

    def rule_remove(self, rule: str) -> list[str]:
        rules = self.filters()["rules"]
        if rule.strip() not in rules:
            raise KeyError(rule)
        rules = [r for r in rules if r != rule.strip()]
        self._set_rules(rules)
        return rules

    def domain(self, domain: str, action: str) -> list[str]:
        """allow | block | clear one domain (a query-log row's buttons): a custom rule `@@||d^` / `||d^`."""
        d = domain.strip().lower().rstrip(".")
        if not DOMAIN_RE.match(d):
            raise ValueError("not a domain name")
        allow, block = f"@@||{d}^", f"||{d}^"
        rules = [r for r in self.filters()["rules"] if r not in (allow, block)]
        if action == "allow":
            rules.append(allow)
        elif action == "block":
            rules.append(block)
        elif action != "clear":
            raise ValueError("allow, block or clear")
        self._set_rules(rules)
        return rules

    def clients(self) -> dict[str, Any]:
        c = self.http.call("/control/clients")
        named = [{"name": x.get("name", ""), "ids": x.get("ids") or [], "filtering": x.get("filtering_enabled"),
                  "safe_browsing": x.get("safebrowsing_enabled"), "parental": x.get("parental_enabled"),
                  "blocked_services": x.get("blocked_services") or []} for x in c.get("clients") or []]
        auto = [{"name": x.get("name", ""), "ip": x.get("ip", ""), "source": x.get("source", "")} for x in c.get("auto_clients") or []]
        return {"clients": named, "auto": auto}


BLOCK_REASONS = frozenset({"FilteredBlackList", "FilteredSafeBrowsing", "FilteredParental", "FilteredBlockedService", "FilteredInvalid"})
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def make(cfg: dict[str, Any]) -> PiHole | AdGuard:
    if cfg.get("flavor") == "adguard":
        return AdGuard(cfg["url"], cfg.get("user", ""), cfg.get("password", ""))
    return PiHole(cfg["url"], cfg.get("password", ""))
