"""project_digest.py: a project whose card could not be written is tried again."""
import project_digest


def test_a_changed_project_stays_stale_until_the_ai_answers(tmp_path):
    root = tmp_path / "projects"
    (root / "lamp").mkdir(parents=True)
    (root / "lamp" / "README.md").write_text("A lamp")
    answers = ["first card"]

    def chat(messages, n):
        if not answers:
            raise OSError("no AI is reachable")
        return {"text": answers.pop(0), "where": "server"}
    d = project_digest.Digests(tmp_path / "digest.json", chat)
    d.set_settings({"roots": [str(root)]})
    d._run(None, False)
    assert d.list()["projects"][0]["summary"] == "first card" and not d.list()["projects"][0]["stale"]
    (root / "lamp" / "new.txt").write_text("x")
    d._run(None, False)                                   # the AI is off
    row = d.list()["projects"][0]
    assert row["summary"] == "first card" and row["stale"] and row["error"]
    answers.append("second card")
    d._run(None, False)
    row = d.list()["projects"][0]
    assert row["summary"] == "second card" and not row["stale"] and not row["error"]
