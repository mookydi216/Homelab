"""Optional antivirus scanning of new files (Pillar: safety).

Uses ClamAV — a proven, free, open-source scanner (GPL-2.0; see CREDITS.md) — if it is installed:
`clamdscan` (fast, talks to the clamd daemon) is preferred, else `clamscan`. If ClamAV is NOT
installed, scanning is a safe no-op that reports "unavailable" and never blocks a transfer — we only
*warn*; we never silently drop files because a scanner is missing.

The output parser is a pure function so it is unit-testable without ClamAV present.
"""

from __future__ import annotations

import glob
import os
import shutil
from typing import Any, Optional


def defender_bin() -> Optional[str]:
    """Windows Defender's command-line scanner, when this is Windows (nothing to install)."""
    if os.name != "nt":
        return None
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pd = os.environ.get("ProgramData", r"C:\ProgramData")
    found = sorted(glob.glob(os.path.join(pd, "Microsoft", "Windows Defender", "Platform", "*", "MpCmdRun.exe")))
    for cand in [*found[::-1], os.path.join(pf, "Windows Defender", "MpCmdRun.exe")]:
        if os.path.isfile(cand):
            return cand
    return None


def clamav_bin() -> Optional[tuple[str, str]]:
    """Return (kind, path): ('daemon', clamdscan) preferred, else ('standalone', clamscan), else
    ('defender', MpCmdRun.exe) on Windows, else None."""
    for kind, name in (("daemon", "clamdscan"), ("standalone", "clamscan")):
        p = shutil.which(name)
        if p:
            return kind, p
    d = defender_bin()
    return ("defender", d) if d else None


def parse_result(returncode: int, output: str) -> dict[str, Any]:
    """Map a clamscan/clamdscan run to a verdict. rc 0 = clean, 1 = infected, 2 = error.
    This is pure (no I/O) so it can be tested with captured sample output."""
    infected = None
    for line in output.splitlines():
        line = line.strip()
        if line.endswith("FOUND"):
            # e.g. "/path/file: Eicar-Test-Signature FOUND"
            name, _, _ = line.rpartition(" FOUND")
            infected = name.split(":", 1)[-1].strip() or "malware"
            break
    if returncode == 0:
        return {"ok": True, "infected": None, "detail": "clean"}
    if returncode == 1 or infected:
        return {"ok": False, "infected": infected or "malware", "detail": f"infected: {infected or 'malware'}"}
    return {"ok": None, "infected": None, "detail": f"scanner error (rc={returncode})"}


class Scanner:
    def __init__(self) -> None:
        found = clamav_bin()
        self.kind = found[0] if found else ""
        self.bin = found[1] if found else ""
        self.available = bool(found)

    def command(self, path: str) -> list[str]:
        if self.kind == "defender":  # custom scan of one file; -DisableRemediation = report only, we delete it ourselves
            return [self.bin, "-Scan", "-ScanType", "3", "-File", path, "-DisableRemediation"]
        if self.kind == "daemon":
            return [self.bin, "--fdpass", "--no-summary", path]
        return [self.bin, "--no-summary", "--stdout", path]

    async def scan_file(self, path: str, runner: Any) -> dict[str, Any]:
        """Scan one file. `runner` is an async (…argv) -> (rc, output) (the agent's `run`)."""
        if not self.available:
            return {"ok": None, "infected": None, "detail": "no scanner installed"}
        try:
            rc, out = await runner(*self.command(path), timeout=120)
        except Exception as e:  # noqa: BLE001
            return {"ok": None, "infected": None, "detail": f"scan failed: {e}"}
        if self.kind == "defender":
            return parse_defender(rc, out)
        return parse_result(rc, out)


def parse_defender(returncode: int, output: str) -> dict[str, Any]:
    """MpCmdRun: exit 0 = no threat, 2 = a threat was found, anything else = it could not scan."""
    if returncode == 0:
        return {"ok": True, "infected": None, "detail": "clean"}
    if returncode == 2:
        return {"ok": False, "infected": "threat found by Windows Defender", "detail": "infected"}
    return {"ok": None, "infected": None, "detail": f"Defender could not scan (rc={returncode})"}


# --------------------------------------------------------------------------- status helpers
def verdict_word(verdict: dict[str, Any]) -> str:
    """A plain word for a scan result: 'clean', 'infected' or 'not scanned'."""
    v = verdict or {}
    if v.get("ok") is True:
        return "clean"
    if v.get("ok") is False:
        return "infected"
    return "not scanned"


def verdict_line(name: str, verdict: dict[str, Any]) -> str:
    """One line for a scanned file: name, verdict word and the threat if any."""
    v = verdict or {}
    line = f"{name or '?'} - {verdict_word(v)}"
    if v.get("infected"):
        line += f" ({v['infected']})"
    elif v.get("ok") is None and v.get("detail"):
        line += f" ({str(v['detail'])[:50]})"
    return line


def scanner_label(kind: str) -> str:
    """A friendly name for the antivirus engine in use."""
    return {"defender": "Windows Defender", "daemon": "ClamAV (daemon)", "clamav": "ClamAV"}.get(
        str(kind or ""), str(kind or "none"))


def scan_summary(verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for a batch scan: clean / infected / unscanned counts."""
    rows = verdicts or []
    clean = sum(1 for v in rows if v.get("ok") is True)
    bad = sum(1 for v in rows if v.get("ok") is False)
    return {"total": len(rows), "clean": clean, "infected": bad, "unscanned": len(rows) - clean - bad,
            "text": f"{clean} clean, {bad} infected" if rows else "nothing scanned"}


def threat_names(verdicts: list[dict[str, Any]]) -> list[str]:
    """Distinct threat names found in a batch of scan results, in order."""
    out: list[str] = []
    for v in verdicts or []:
        t = (v or {}).get("infected")
        if t and t not in out:
            out.append(t)
    return out
