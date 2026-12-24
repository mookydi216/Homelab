"""M2 #8 code companion (safe part): run the agent's tests overnight and report NEW failures. It never edits code.

`run_all(dir, python, timeout)` runs each test_*.py file on its own (as the handoff advises), nice 19, with a time budget; `compare(base, now)`
names the files that passed before and fail now (a known-failing file is not news). The first run becomes the baseline. Changes stay
for the owner or OpenCode to review: this module only looks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any


def run_all(folder: Path, python: str, budget_s: float = 2400, per_file_s: float = 240, only: list[str] | None = None) -> dict[str, Any]:
    t0 = time.time()
    if subprocess.run([python, "-c", "import pytest"], capture_output=True, timeout=60, check=False).returncode:
        # without pytest every file "failed", so nothing was ever checked and nobody was told
        return {"t": int(t0), "secs": 0, "results": {}, "error": "pytest is not installed for the agent's Python"}
    results: dict[str, str] = {}
    # SAFETY: tests never get the live config dir (a test once overwrote cbz-lang-cache.json). Every HOMELAB_* variable is dropped
    # and the config path points into a throw-away folder, so any state file a test writes lands there.
    sandbox = Path(tempfile.mkdtemp(prefix="homelab-codecheck-"))
    (sandbox / "config.toml").write_text('name = "CodeCheck"\ntoken = "codecheck-token"\n', encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOMELAB_")}
    env.update(HOMELAB_AGENT_CONFIG=str(sandbox / "config.toml"), HOMELAB_FILES_INDEX="0")
    files = sorted(folder.glob("test_*.py"))
    if only is not None:
        files = [f for f in files if f.name in only]
    for f in files:
        if time.time() - t0 > budget_s:
            results[f.name] = "skipped"
            continue
        try:
            r = subprocess.run(["nice", "-n", "19", python, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", f.name], cwd=folder,
                               capture_output=True, text=True, timeout=per_file_s, check=False, env=env)
            # script-style files (module-level asserts, no test functions) run at import: pytest then exits 5 = "no tests ran" when every assert
            # held, and 1/2 when one failed - so 0 and 5 are both a pass
            results[f.name] = "pass" if r.returncode in (0, 5) else "fail"
        except subprocess.TimeoutExpired:
            results[f.name] = "timeout"
    shutil.rmtree(sandbox, ignore_errors=True)
    return {"t": int(time.time()), "secs": int(time.time() - t0), "results": results}


def compare(base: dict[str, str], now: dict[str, str]) -> list[str]:
    """Files that passed in the baseline and fail now."""
    return sorted(n for n, v in now.items() if v == "fail" and base.get(n) == "pass")
