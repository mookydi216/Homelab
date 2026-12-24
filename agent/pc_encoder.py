"""Film encodes on the gaming PC's RTX GPU (owner request 2026-11-29: "use the gaming pc rtx5070 for the movies").

The PC helper (tools/gaming-pc/helper.ps1, 1.3+) runs one ffmpeg job at a time with NVENC. The files never pass
through the helper itself: ffmpeg on the PC reads the film from this agent's short-lived media link (/ui/m/<ticket>,
Range-capable, home network only) and the finished file is sent back with curl.exe to a one-time upload link
(/ui/up/<ticket>) that accepts only the PC's own address and only writes the normalizer's temp file. The server
then checks the result exactly like a local encode before it replaces anything.

The helper builds the ffmpeg command itself from a fixed template; the server only picks codec, quality, size and
the two links, so the server can never make the PC run an arbitrary command.
"""

from __future__ import annotations

import socket
import time
from pathlib import Path
from typing import Any, Callable

MIN_HELPER = (1, 3)


def _version(v: Any) -> tuple[int, ...]:  # noqa: ANN401
    try:
        return tuple(int(x) for x in str(v).split(".")[:2])
    except ValueError:
        return (0,)


class PcEncoder:
    def __init__(self, pc: Any, tickets: Any, port: int = 8791,  # noqa: ANN401
                 log: Callable[[str], None] | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        self.pc = pc
        self.tickets = tickets
        self.port = port
        self.log = log or (lambda m: None)
        self.sleep = sleep
        self._ok_at = 0.0
        self._ok = False
        self.wake_for_films = True

    def _host(self) -> str:
        return str((getattr(self.pc, "cfg", {}) or {}).get("host") or "")

    def available(self, wake: bool = False) -> bool:
        """Paired, online and new enough (cached 60 s). With `wake`, wake a sleeping PC and wait up to 3 min."""
        if not self._host() or not (getattr(self.pc, "cfg", {}) or {}).get("token"):
            return False
        if not self._gpu_free():
            return False          # 2026-12-02 (D2): a heavy game is running (or "Stop GPU jobs" was pressed): encode on the server
        if time.time() - self._ok_at < 60:
            return self._ok
        ok = self._probe()
        if not ok and wake and self.wake_for_films:
            try:
                if self.pc.wake():
                    for _ in range(36):
                        self.sleep(5)
                        if self._probe():
                            ok = True
                            break
            except Exception:  # noqa: BLE001 - no MAC / no network: just encode here
                pass
        self._ok, self._ok_at = ok, time.time()
        return ok

    def _gpu_free(self) -> bool:
        """gpu_share.decide() on the helper's last status: no background GPU job beside a heavy game, and never after a manual stop."""
        try:
            import gpu_share
            st = getattr(self.pc, "live", {}).get("helper") or {}
            gpu = st.get("gpu") or {}
            sample = {"game": bool(st.get("games")), "gpu_util": gpu.get("util"),
                      "vram_free_mb": max(0.0, float(gpu.get("mem_total") or 0) - float(gpu.get("mem_used") or 0)),
                      "power_w": gpu.get("power_w"), "power_limit_w": gpu.get("power_limit_w")}
            return bool(gpu_share.decide(sample, manual_stop=bool((getattr(self.pc, "cfg", {}) or {}).get("gpu_manual_stop")))["allow"])
        except Exception:  # noqa: BLE001 - a broken check must not stop encodes that were allowed before
            return True

    def _probe(self) -> bool:
        try:
            hello = self.pc.http("GET", f"http://{self._host()}:8795/hello", None, "", 3)
        except Exception:  # noqa: BLE001
            return False
        return isinstance(hello, dict) and hello.get("paired") and _version(hello.get("version")) >= MIN_HELPER \
            and bool(hello.get("encode"))

    def _lan_ip(self) -> str:
        """This server's address as the PC sees it (the interface that routes to the PC)."""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((self._host(), 8795))
            return s.getsockname()[0]
        finally:
            s.close()

    def encode(self, src: Path, out: Path, params: dict[str, Any], timeout: float,
               stopped: Callable[[], bool] = lambda: False) -> None:
        """Run one encode on the PC; returns when `out` holds the uploaded result. Raises RuntimeError on failure."""
        size = src.stat().st_size
        read_tok = self.tickets.issue(src, "video/x-matroska", src.name)
        up_tok = self.tickets.issue(out, "upload", out.name, upload=True, max_bytes=size + (64 << 20),
                                    from_ip=self._host())
        try:
            self._encode(src, out, params, timeout, stopped, read_tok, up_tok)
        finally:                              # a late upload must not write over the next encode, or leave a stray film
            for tok in (read_tok, up_tok):
                info = self.tickets.get(tok)
                if info:
                    info["exp"] = 0

    def _encode(self, src: Path, out: Path, params: dict[str, Any], timeout: float, stopped: Callable[[], bool],
                read_tok: str, up_tok: str) -> None:
        base = f"http://{self._lan_ip()}:{self.port}"
        body = {**params, "input": f"{base}/ui/m/{read_tok}", "upload": f"{base}/ui/up/{up_tok}",
                "ext": src.suffix.lower()}
        r = self.pc.helper("POST", "/encode", body, 15)
        job = str((r or {}).get("job") or "")
        if not job:
            raise RuntimeError(f"the gaming PC did not start the encode ({(r or {}).get('error', 'no job')})")
        self.log(f"pc encode {job}: {src.name}")
        start, last_seen = time.time(), time.time()
        while True:
            self.sleep(10)
            if stopped():
                self._cancel(job)
                raise RuntimeError("stopped")
            if time.time() - start > timeout:
                self._cancel(job)
                raise RuntimeError("the gaming PC took too long")
            try:
                st = self.pc.helper("GET", f"/encode/{job}", None, 10) or {}
                last_seen = time.time()
            except Exception:  # noqa: BLE001 - asleep / rebooted / network blip
                if time.time() - last_seen > 300:
                    raise RuntimeError("lost contact with the gaming PC during the encode") from None
                continue
            try:
                self.pc.mark_used()   # never auto-sleep it in the middle of a film
            except Exception:  # noqa: BLE001
                pass
            state = str(st.get("state") or "")
            if state == "failed":
                raise RuntimeError("gaming PC encode failed: " + str(st.get("error") or "")[:300])
            if state == "done":
                info = self.tickets.get(up_tok) or {}
                if not info.get("received") or not out.is_file() or out.stat().st_size <= 0:
                    raise RuntimeError("the gaming PC finished but the file did not arrive")
                return

    def _cancel(self, job: str) -> None:
        try:
            self.pc.helper("POST", f"/encode/{job}/cancel", {}, 10)
        except Exception:  # noqa: BLE001
            pass
