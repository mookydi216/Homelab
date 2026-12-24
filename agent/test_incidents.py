import incidents as i


def test_classify_known_failures():
    assert i.classify("kernel: Out of memory: Killed process 123")[0] == "oom"
    assert i.classify("OSError: [Errno 28] No space left on device")[0] == "disk_full"
    assert i.classify("AAPT2 Link timed out")[0] in ("net", "build_timeout")
    assert i.classify("all fine")[0] == "unknown"


def test_incident_keeps_the_log_tail_and_only_catalog_actions():
    log = "\n".join(f"line {n}" for n in range(30)) + "\nbind: address already in use"
    x = i.incident("container_exit", "homelab-tor", log, {"cpu": 12, "ram": "91 %"}, now=100)
    assert x["kind"] == "port_busy" and x["fix_action"] == "restart_container" and "ram 91 %" in x["cause"]
    assert len(x["log_tail"].splitlines()) == 12 and x["id"] == "100:homelab-tor"
    assert {r[4] for r in i.RULES} <= {"", "restart_container", "free_space_plan", "rerun_build"}
