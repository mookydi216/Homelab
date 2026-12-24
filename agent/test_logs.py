"""Masking secrets in the log the phone can read (I14). Run: python test_logs.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

from logs import MASK, agent_log, mask, tail_file


def test_masks_known_values_and_shapes() -> None:
    token = "Zx9-k2LmQwErTyUiOpAsDfGhJkL1234567890ab"
    lines = {
        f"agent token {token} leaked": f"agent token {MASK} leaked",
        "  MASTER CONTROL CODE (write it down NOW): 456699648746": "  MASTER CONTROL CODE (write it down NOW): " + MASK,
        "cloudflared --token eyJhIjoiYWJjIiwidCI6IjEyMyJ9.sig": "cloudflared --token " + MASK,
        "Authorization: Bearer abcdefghijklmnop": "Authorization: Bearer " + MASK,
        'web_password = "hunter2hunter2"': "web_password = " + MASK,
        "password=letmein123 user=anna": "password=" + MASK + " user=anna",
        "session sk_0123456789abcdefABCDEF used": "session " + MASK + " used",
    }
    for line, want in lines.items():
        assert mask(line, [token]) == want, (line, mask(line, [token]))


def test_keeps_ordinary_lines() -> None:
    for line in ("Homelab agent 'pc' on port 8791", "Tunnel: https://blue-sky.trycloudflare.com",
                 "==== agent starting 2026-10-12 23:16:27 (pid 7924) ====",
                 "C:\\ProgramData\\HomelabAgent\\venv\\Lib\\site-packages\\uvicorn\\server.py", "GET /v1/sync 200"):
        assert mask(line) == line, (line, mask(line))


def test_reads_the_newest_lines() -> None:
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "agent.log"
        log.write_text("".join(f"line {i}\n" for i in range(5000)))
        assert tail_file(log, 3) == ["line 4997", "line 4998", "line 4999"]
        src, got = agent_log(Path(d) / "nowhere", Path(d), 2)
        assert src == str(log) and got == ["line 4998", "line 4999"]


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    print(f"\n{len(tests)}/{len(tests)} log tests passed")
