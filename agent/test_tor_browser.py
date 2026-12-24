"""2026-11-30 owner: Tor Browser in a separate container. Pure command-line tests, no Docker needed."""
from pathlib import Path
import tempfile

import tor_browser


class Fake:
    def __init__(self, image=True, running=False):
        self.calls = []
        self.image, self.running = image, running

    def __call__(self, *a, **k):
        self.calls.append(list(a))
        if a[:2] == ("docker", "ps"):
            return type("R", (), {"stdout": "Up 2 minutes\n" if self.running else "Exited (0)\n" if self.image else "",
                                  "stderr": "", "returncode": 0})()
        return type("R", (), {"stdout": "", "stderr": "", "returncode": 0 if self.image else 1})()


def test_command_line_is_loopback_only_and_capped():
    d = Path(tempfile.mkdtemp())
    fake = Fake()
    t = tor_browser.TorBrowser(port=5913, socks=9150, folder=d / "Tor Browser", runner=fake)
    a = t.argv()
    assert a[:2] == ["docker", "run"]
    assert "127.0.0.1:5913:5900" in a and "127.0.0.1:9150:9150" in a
    assert "--memory" in a and "2g" in a and "--cpus" in a and "1" in a
    assert any(str(d / "Tor Browser" / "files") in x and x.endswith(":/downloads") for x in a)
    assert not any(x in a for x in ("--rm", "-P", "0.0.0.0"))


def test_start_requires_the_built_image_and_stop_keeps_the_container():
    d = Path(tempfile.mkdtemp())
    fake = Fake(image=False)
    t = tor_browser.TorBrowser(folder=d, runner=fake)
    assert "isn't built" in t.start()
    fake.image = True
    assert t.start() == "" and any(x[:2] in (["docker", "run"], ["docker", "start"]) for x in fake.calls)
    fake.calls.clear()
    t.stop()
    assert fake.calls == [["docker", "stop", "homelab-tor-browser"]]
    assert not any("rm" in x for x in fake.calls)
    assert t.proxy == "socks5h://127.0.0.1:9050"   # 2026-11-30: downloads use the small Tor proxy container


def test_status_reports_a_missing_container_without_crashing():
    fake = Fake(image=False)
    t = tor_browser.TorBrowser(folder=Path(tempfile.mkdtemp()), runner=fake)
    s = t.status()
    assert s["running"] is False and "docker build" in s["setup"]
    assert s["port"] == 5913 and s["socks"] == 9150


def test_tor_proxy_starts_host_network_container(tmp_path) -> None:
    import subprocess

    class Fake:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []
            self.exists = False

        def __call__(self, *args, timeout=90):
            a = list(args)
            self.calls.append(a)
            if a[:2] == ["docker", "start"]:
                return subprocess.CompletedProcess(a, 0 if self.exists else 1, "", "no such container")
            return subprocess.CompletedProcess(a, 0, "", "")

    import shutil
    fake = Fake()
    t = tor_browser.TorBrowser(folder=tmp_path / "Tor Browser", runner=fake)
    old = shutil.which
    try:
        tor_browser.shutil.which = lambda n: "/usr/bin/docker"
        assert t.proxy_start() == ""
    finally:
        tor_browser.shutil.which = old
    run = next(c for c in fake.calls if c[:2] == ["docker", "run"])
    assert "--network" in run and "host" in run and run[-1] == tor_browser.PROXY_IMAGE
    assert t.proxy_status()["port"] == 9050
