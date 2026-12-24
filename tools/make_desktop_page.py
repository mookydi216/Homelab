#!/usr/bin/env python3
"""Regenerate desktop/page.html from desktop/page.tpl.html.

    python tools/make_desktop_page.py          # write desktop/page.html
    python tools/make_desktop_page.py --check  # exit 1 if page.html is out of date (CI)

page.html = page.tpl.html with the shared "Looks" block (<style id="looks"> … </script>) from
agent/webui_server.py inserted before </head>, so the desktop app and the web UI share one set of looks.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "agent" / "webui_server.py"
TPL = ROOT / "desktop" / "page.tpl.html"
PAGE = ROOT / "desktop" / "page.html"


def build() -> str:
    m = re.search(r'<style id="looks">.*?</script>', SERVER.read_text(encoding="utf-8"), re.S)
    if not m:
        sys.exit(f'no <style id="looks"> … </script> block in {SERVER}')
    tpl = TPL.read_text(encoding="utf-8")
    if "</head>" not in tpl:
        sys.exit(f"no </head> in {TPL}")
    return tpl.replace("</head>", m.group(0) + "\n</head>", 1)


def main() -> None:
    page = build()
    if "--check" in sys.argv:
        if not PAGE.exists() or PAGE.read_text(encoding="utf-8") != page:
            sys.exit("desktop/page.html is out of date - run: python tools/make_desktop_page.py")
        print("desktop/page.html is up to date")
        return
    PAGE.write_text(page, encoding="utf-8", newline="")
    print(f"wrote {PAGE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
