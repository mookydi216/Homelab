"""Service dependency map (database -> API -> frontend) and cascade suppression of alerts.

Edges come from two places: what Docker Compose already knows (`depends_on` labels, container links) and edges the
owner draws by hand (`deps.json`). When a service has an alert, every alert on a service that (directly or
indirectly) depends on it is held back and reported as a consequence: you get one alert for the database, not a
dozen for everything on top of it.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

import jsonfile

ALERT_NAME = re.compile(r"^(?:c|a|svc):([^:]+)(?::|$)")


class Deps:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.manual: dict[str, list[str]] = {}  # service -> what it needs
        self.auto: dict[str, list[str]] = {}
        self.ignore: set[str] = set()
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.manual = {k: list(v) for k, v in d.get("edges", {}).items()}
            self.ignore = set(d.get("ignore", []))
        except (OSError, ValueError, AttributeError):
            pass

    def _save(self) -> None:
        jsonfile.save(self.path, {"edges": self.manual, "ignore": sorted(self.ignore)}, indent=1, private=False)

    def set_needs(self, service: str, needs: list[str]) -> None:
        service = service.strip()[:80]
        needs = [n.strip()[:80] for n in needs if n.strip() and n.strip() != service]
        if not service:
            raise ValueError("name the service")
        if needs:
            self.manual[service] = sorted(set(needs))
        else:
            self.manual.pop(service, None)
        self._save()

    def set_ignored(self, service: str, ignored: bool) -> None:
        (self.ignore.add if ignored else self.ignore.discard)(service)
        self._save()

    def graph(self) -> dict[str, set[str]]:
        g: dict[str, set[str]] = {}
        for src in (self.auto, self.manual):
            for svc, needs in src.items():
                g.setdefault(svc, set()).update(needs)
                for n in needs:
                    g.setdefault(n, set())
        for ig in self.ignore:
            g.pop(ig, None)
            for needs in g.values():
                needs.discard(ig)
        return g

    def needs_all(self, service: str, g: dict[str, set[str]] | None = None) -> set[str]:
        """Everything `service` depends on, directly or not (cycles are harmless)."""
        g = g if g is not None else self.graph()
        seen: set[str] = set()
        todo = list(g.get(service, ()))
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo.extend(g.get(n, ()))
        seen.discard(service)
        return seen

    def layers(self) -> list[list[str]]:
        """Services grouped by depth, bases first (for drawing)."""
        g = self.graph()
        depth: dict[str, int] = {}

        def d(n: str, stack: tuple[str, ...] = ()) -> int:
            if n in depth:
                return depth[n]
            if n in stack:
                return 0
            depth[n] = 1 + max((d(m, stack + (n,)) for m in g.get(n, ())), default=-1)
            return depth[n]

        for n in g:
            d(n)
        out: list[list[str]] = []
        for n, k in sorted(depth.items(), key=lambda x: (x[1], x[0])):
            while len(out) <= k:
                out.append([])
            out[k].append(n)
        return out

    def filter(self, alerts: list[dict[str, str]]) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
        """(alerts to show, held-back alerts with their cause). A held-back alert says which base service is the cause."""
        g = self.graph()
        failing: dict[str, str] = {}
        for a in alerts:
            m = ALERT_NAME.match(a["id"])
            if m:
                failing.setdefault(m.group(1), a["id"])
        kept, held = [], []
        for a in alerts:
            m = ALERT_NAME.match(a["id"])
            if m:
                down = sorted(n for n in self.needs_all(m.group(1), g) if n in failing)
                # in a cycle nothing is the root: hold it back on one cause
                roots = [n for n in down if not any(x in failing for x in self.needs_all(n, g))] or down[:1]
                if roots:
                    held.append({"id": a["id"], "x": a["x"], "because": roots})
                    continue
            kept.append(a)
        if held:
            roots = sorted({r for h in held for r in h["because"]})
            kept.append({"id": "cascade:" + ",".join(roots), "x": f"{len(held)} more alert(s) hidden because {', '.join(roots)} is down: "
                         + ", ".join(ALERT_NAME.match(h["id"]).group(1) for h in held)[:200]})  # type: ignore[union-attr]
        return kept, held


def parse_compose_depends(label: str) -> list[str]:
    """`com.docker.compose.depends_on` looks like `db:service_started:false,cache:service_healthy:false`."""
    return [p.split(":")[0] for p in (label or "").split(",") if p.split(":")[0]]


# --------------------------------------------------------------------------- status helpers
def layer_line(layer: list[str], index: int = 0) -> str:
    """One line for a dependency layer: which services can start at this stage."""
    names = sorted(layer or [])
    return f"layer {index + 1}: " + (", ".join(names) if names else "(empty)")


def graph_text(graph: dict[str, set[str]]) -> str:
    """A readable dependency map: each service and what it needs."""
    out = []
    for name in sorted(graph or {}):
        needs = sorted(graph[name] or [])
        out.append(f"{name}" + (f" -> {', '.join(needs)}" if needs else ""))
    return "\n".join(out) if out else "no dependencies"


def cascade_line(held: dict[str, Any]) -> str:
    """One line for a held-back alert and the service causing it."""
    h = held or {}
    cause = ", ".join(sorted(h.get("because") or []))
    return f"{h.get('x') or h.get('id', 'alert')}" + (f" (because {cause})" if cause else "")


def cascade_summary(held: list[dict[str, Any]]) -> dict[str, Any]:
    """A card for held-back alerts: count and the root causes."""
    rows = held or []
    causes = sorted({c for h in rows for c in (h.get("because") or [])})
    return {"held": len(rows), "causes": causes,
            "text": f"{len(rows)} alert{'s' if len(rows) != 1 else ''} hidden by {', '.join(causes)}" if causes else "no hidden alerts"}


def needs_text(service: str, needs: set[str]) -> str:
    """A plain line for what one service depends on."""
    n = sorted(needs or [])
    return f"{service} needs {', '.join(n)}" if n else f"{service} has no dependencies"


async def discover(run: Callable[..., Awaitable[tuple[int, str]]]) -> dict[str, list[str]]:
    """Ask Docker for each container's compose dependencies and links."""
    code, ids = await run("docker", "ps", "-aq", timeout=15)
    if code != 0 or not ids.split():
        return {}
    code, out = await run("docker", "inspect", "--format",
                          '{{.Name}}|{{index .Config.Labels "com.docker.compose.service"}}|{{index .Config.Labels "com.docker.compose.depends_on"}}|{{json .HostConfig.Links}}',
                          *ids.split(), timeout=30)
    if code != 0:
        return {}
    rows = []
    for line in out.splitlines():
        parts = line.split("|", 3)
        if len(parts) == 4:
            rows.append(parts)
    by_service = {svc: name.lstrip("/") for name, svc, _, _ in rows if svc}
    res: dict[str, list[str]] = {}
    for name, svc, dep, links in rows:
        me = name.lstrip("/")
        needs = [by_service.get(s, s) for s in parse_compose_depends(dep)]
        try:
            needs += [str(x).split(":")[0].lstrip("/") for x in json.loads(links) or []]
        except ValueError:
            pass
        if needs:
            res[me] = sorted(set(needs))
    return res
