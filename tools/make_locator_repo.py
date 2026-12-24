#!/usr/bin/env python3
"""Export the watch-locator part of Homelab as its own small repository.

    python tools/make_locator_repo.py ../watch-locator

Writes (into an empty or new folder):
  agent/   locator.py, secure.py, security.py, jsonfile.py, routes_find_watch.py - copied unchanged from agent/ -
           plus the few stand-ins and run.py from tools/locator_repo/ (so the routes are never a second copy)
  watch/   the watch app, which reports its position
  finder/  the Watch Finder phone app, which shows it
  test_smoke.py, requirements.txt, README.md, LICENSE
Nothing personal is copied: no config, tokens, data or signing keys.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PART = ROOT / "tools" / "locator_repo"
AGENT_FILES = ("locator.py", "secure.py", "security.py", "jsonfile.py", "routes_find_watch.py")
SKIP = shutil.ignore_patterns("build", ".gradle", ".kotlin", ".idea", "local.properties", "*.keystore", "*.jks", "__pycache__")

README = """# Watch locator

Find your Wear OS watch on a map. The watch reports where it is (and its battery); the Watch Finder app on a phone
shows it, can ask for a fresh fix, and can speed up reports when the watch is lost.

* `agent/` - a small server. `python agent/run.py` (needs `pip install -r requirements.txt`). Everything between the
  apps and the server is encrypted with a key that only your devices have.
* `watch/` - the watch app. `finder/` - the Watch Finder phone app.
* Pair: on the server PC open `http://127.0.0.1:8791/local/pairing` for five words, then type them in the app.
  Away from home, give the server a tunnel (for example Cloudflare's `cloudflared tunnel --url http://localhost:8791`)
  and start it with `LOCATOR_TUNNEL=<that address>`.

This is a cut-down export of [Homelab](https://github.com/); `agent/` files are copied as they are in Homelab.
Test: `pip install pytest httpx && pytest`.
"""


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    out = Path(sys.argv[1]).resolve()
    if out.exists() and any(out.iterdir()):
        print(f"{out} is not empty")
        return 1
    (out / "agent").mkdir(parents=True)
    for f in AGENT_FILES:
        shutil.copy2(ROOT / "agent" / f, out / "agent" / f)
    for f in (PART / "shims").iterdir():
        shutil.copy2(f, out / "agent" / f.name)
    shutil.copy2(PART / "run.py", out / "agent" / "run.py")
    for f in ("requirements.txt", "test_smoke.py"):
        shutil.copy2(PART / f, out / f)
    shutil.copy2(ROOT / "LICENSE", out / "LICENSE")
    for app in ("watch", "finder"):
        shutil.copytree(ROOT / app, out / app, ignore=SKIP)
    (out / "README.md").write_text(README, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
