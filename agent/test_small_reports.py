"""jobs_done.py, and a saved web page as a book (routes_more). Run: python test_small_reports.py"""
import json, os, tempfile
import xml.dom.minidom
from pathlib import Path

D = Path(tempfile.mkdtemp())
(D / "config.toml").write_text('name = "T"\ntoken = "testtoken"\n')
for _k, _f in (("AGENT_CONFIG", "config.toml"), ("ACCESS", "access.json"), ("SECURITY", "security.json"), ("PROFILES", "profiles.json"), ("CLOUD", "cloud")):
    os.environ["HOMELAB_" + _k] = str(D / _f)
os.environ["HOMELAB_FILES_INDEX"] = "0"

import jobs_done


def test_lines_without_a_time_go_away_after_two_hours():
    jobs_done.setup(D)
    f = D / "jobs-done.jsonl"
    f.write_text('{"key": "a", "text": "copied"}\n[1]\nnot json\n')
    assert [a["id"] for a in jobs_done.alerts()] == ["done:a"]
    rows = [json.loads(x) for x in f.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["at"] > 0
    f.write_text(json.dumps({**rows[0], "at": rows[0]["at"] - jobs_done.SHOW_S - 1}) + "\n")
    assert jobs_done.alerts() == [] and f.read_text() == ""


def test_a_web_page_becomes_wellformed_xhtml():
    import routes_more
    page = "a &amp; b < c<br>x<script>bad()</script><p>one<p>two<ul><li>1<li>2<ul><li>in</ul></ul><img src=x></div><em>open"
    out = routes_more._xhtml(page)
    xml.dom.minidom.parseString(f"<body>{out}</body>")
    assert "bad" not in out and "a &amp; b &lt; c<br/>x" in out and "<li>2<ul><li>in</li></ul></li>" in out and out.endswith("<em>open</em>")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("  ok ", name)
