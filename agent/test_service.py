"""Service control: which processes a restart ends (only agent *servers* from this folder).

Run: python test_service.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import service

SLEEPER = "import time\ntime.sleep(60)\n"


def spawn(cwd: Path, *args: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, *args], cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_server_args() -> None:
    assert service._SERVER_ARGS.match("")
    assert service._SERVER_ARGS.match('--log C:\\ProgramData\\HomelabAgent\\agent.log')
    for cli in ("pair", "restart", "status", "master reset", "profile add me"):
        assert not service._SERVER_ARGS.match(cli), cli


def test_finds_only_servers_from_this_folder() -> None:
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        here, other = Path(a), Path(b)
        for d in (here, other):
            (d / "agent.py").write_text(SLEEPER)
        procs = {
            "relative": spawn(here, "agent.py"),
            "absolute+log": spawn(other, str(here / "agent.py"), "--log", str(here / "agent.log")),
            "cli": spawn(here, "agent.py", "pair"),
            "other folder": spawn(other, "agent.py"),
        }
        try:
            time.sleep(0.5)
            found = {p.pid for p in service.leftover_processes(here)}
            assert procs["relative"].pid in found
            assert procs["absolute+log"].pid in found
            assert procs["cli"].pid not in found
            assert procs["other folder"].pid not in found
            assert service.kill_leftovers(here) == 2
            assert procs["relative"].poll() is not None and procs["absolute+log"].poll() is not None
            assert procs["cli"].poll() is None
        finally:
            for p in procs.values():
                p.kill()
                p.wait()


def test_spares_the_tunnel_service() -> None:
    """A restart ends the agent's own cloudflared, never the Homelab Tunnel's (I2)."""
    if os.name == "nt":
        return  # a copied python.exe needs its DLLs beside it; the logic is the same
    import shutil
    with tempfile.TemporaryDirectory() as a:
        here = Path(a)
        (here / "agent.py").write_text(SLEEPER)
        fake = here / "cloudflared"  # any program at that path counts as "the cloudflared beside the agent"
        shutil.copy(os.path.realpath(sys.executable), fake)
        own = subprocess.Popen([str(fake), "-c", SLEEPER, "tunnel", "--url", "http://127.0.0.1:8791"])
        svc = subprocess.Popen([str(fake), "-c", SLEEPER, "tunnel", "--metrics", service.TUNNEL_METRICS])
        try:
            time.sleep(0.5)
            found = {p.pid for p in service.leftover_processes(here)}
            assert own.pid in found and svc.pid not in found, found
        finally:
            for p in (own, svc):
                p.kill()
                p.wait()


def test_reads_the_tunnel_address() -> None:
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):  # noqa: ANN002
            pass

        def do_GET(self):  # noqa: N802
            body = b'{"hostname": "blue-sky.trycloudflare.com"}' if self.path == "/quicktunnel" else b"{}"
            self.send_response(200); self.end_headers(); self.wfile.write(body)

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert service.read_tunnel_url(f"127.0.0.1:{srv.server_port}") == "https://blue-sky.trycloudflare.com"
    finally:
        srv.shutdown()
    assert service.read_tunnel_url("127.0.0.1:1") == ""  # nothing there


def test_open_log_rotates_big_logs() -> None:
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "agent.log"
        log.write_bytes(b"x" * (10 * 2**20 + 1))
        out, err = sys.stdout, sys.stderr
        try:
            service.open_log(str(log))
            print("hello")
            sys.stdout.close()
        finally:
            sys.stdout, sys.stderr = out, err
        assert (Path(d) / "agent.log.1").stat().st_size > 10 * 2**20
        assert "hello" in log.read_text()


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    print(f"\n{len(tests)}/{len(tests)} service tests passed")
