"""A3: weekly restore drill - proves a backup can really be restored (restore_drill.py has the checks).

  GET  /v1/backups/drill        last result per plan + when the next drill is due
  POST /v1/backups/drill/run    run one drill now ({plan?}: default = the next plan in the rotation)

Once a week (Sunday, or when 7 days have passed) it takes ONE plan (rotating), restores up to 12 small files of its newest
snapshot into ~/homelab-restore-drill/<date>/ (HDD scratch folder, deleted afterwards - only that folder), and checks that
every file came back with the size the snapshot lists and that restored .json/.toml files still parse. A failed drill is an
alert ("restore test failed") until the next good one. Nothing is ever restored over live data.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException

import jsonfile
import restore_drill as rd
from server_app import ALERT_SOURCES, CONFIG_PATH, app, backup_plans, backup_runner, manager_auth

STATE = CONFIG_PATH.parent / "restore-drill.json"
SCRATCH = Path.home() / "homelab-restore-drill"
WEEK = 7 * 86400
_lock = threading.Lock()


def _state() -> dict[str, Any]:
    s = jsonfile.load(STATE, {})
    return s if isinstance(s, dict) else {}


def _all_files(restic: Any, snap: str) -> list[dict[str, Any]]:  # noqa: ANN401
    """Every file node of a snapshot (restic ls --json), small ones first."""
    r = restic.run("ls", "--json", snap, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(restic._err(r))  # noqa: SLF001
    out = []
    for line in r.stdout.splitlines():
        try:
            n = json.loads(line)
        except ValueError:
            continue
        if n.get("struct_type") == "node" and n.get("type") == "file" and 0 < int(n.get("size") or 0) <= 2_000_000:
            out.append(n)
    return out


def _same_on_disk(restored: Path, nodes: list[dict[str, Any]]) -> bool:
    """A file that can't be read but is the same on the PC was like that before the backup: the backup is right."""
    data = restored.read_bytes()
    for n in nodes:
        src = Path(str(n["path"]))
        if src.name == restored.name and src.is_file() and src.stat().st_size == len(data) and src.read_bytes() == data:
            return True
    return False


def drill_one(pid: str) -> dict[str, Any]:
    """Restore a sample of plan `pid`'s newest snapshot into a scratch folder, check it, delete the folder."""
    restic = backup_runner.restic(pid)
    snaps = restic.snapshots()
    if not snaps:
        return {"plan": pid, "ok": False, "error": "this plan has no snapshot yet", "t": int(time.time())}
    snap = snaps[0]["id"]
    nodes = _all_files(restic, snap)
    # a spread of small files: configs/json/toml first (they prove the content is readable), then others
    nodes.sort(key=lambda n: (not str(n.get("name", "")).endswith((".json", ".toml")), n.get("size", 0)))
    pick = nodes[:12]
    if not pick:
        return {"plan": pid, "ok": False, "snapshot": snap, "error": "no small files to test", "t": int(time.time())}
    scratch = SCRATCH / dt.date.today().isoformat()
    day = scratch / pid
    bad: list[str] = []
    try:
        for n in pick:
            try:
                got = restic.restore(snap, n["path"], day)
                if got.stat().st_size != int(n["size"]):
                    bad.append(n["path"])
            except Exception as e:  # noqa: BLE001
                bad.append(f"{n['path']}: {str(e)[:80]}")
        manifest = {"files": {}}  # sizes were compared above; verify() adds the parse check + file count
        res = rd.verify(day, manifest, sample=0)
        res["parse_errors"] = [r for r in res["parse_errors"] if not _same_on_disk(day / r, pick)]
        ok = not bad and not res["parse_errors"]
        return {"plan": pid, "ok": ok, "snapshot": snap, "files": len(pick), "bad": bad[:10],
                "parse_errors": res["parse_errors"], "t": int(time.time()),
                "error": "" if ok else "some restored files did not match"}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)  # only this scratch folder


def run(plan: str = "") -> dict[str, Any]:
    with _lock:
        st = _state()
        names = [p["id"] for p in backup_plans.public()]
        pid = plan or rd.next_set(names, str(st.get("last", "")))
        if not pid:
            return {"ok": False, "error": "no backup plans"}
        try:
            r = drill_one(pid)
        except Exception as e:  # noqa: BLE001
            r = {"plan": pid, "ok": False, "error": str(e)[:200], "t": int(time.time())}
        st.setdefault("results", {})[pid] = r
        st["last"], st["t"] = pid, r["t"]
        jsonfile.save(STATE, st)
        return r


def _due() -> bool:
    st = _state()
    return time.time() - float(st.get("t", 0)) >= WEEK and dt.date.today().weekday() == 6 or time.time() - float(st.get("t", 0)) >= 2 * WEEK


def _weekly() -> None:
    time.sleep(1800)
    while True:
        try:
            if _due():
                run()
        except Exception:  # noqa: BLE001 - the loop must survive
            pass
        time.sleep(6 * 3600)


def _alerts() -> list[dict[str, str]]:
    out = []
    for pid, r in (_state().get("results") or {}).items():
        if not r.get("ok"):
            out.append({"id": f"drill:{pid}", "x": f"Restore test failed for backup plan {pid}: {r.get('error') or 'files did not match'}. "
                        "The backup may not be usable - run it again or check the backup drive.",
                        "actions": [{"label": "Test again", "method": "POST", "path": "/v1/backups/drill/run", "body": {"plan": pid}}]})
    return out


if _alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_alerts)
threading.Thread(target=_weekly, name="restore-drill", daemon=True).start()


@app.get("/v1/backups/drill", dependencies=[Depends(manager_auth)])
async def drill_state() -> Any:  # noqa: ANN401
    st = _state()
    nxt = int(float(st.get("t", 0)) + WEEK)
    return {"results": st.get("results", {}), "last": st.get("last", ""), "next_after": nxt}


@app.post("/v1/backups/drill/run", dependencies=[Depends(manager_auth)])
async def drill_run(body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    pid = str((body or {}).get("plan", ""))
    if pid and pid not in [p["id"] for p in backup_plans.public()]:
        raise HTTPException(404, "no such backup plan")
    threading.Thread(target=run, args=(pid,), name="restore-drill-now", daemon=True).start()
    return {"started": True, "plan": pid or "next in the rotation"}
