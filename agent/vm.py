"""The Linux test machine (R10) and the remote web browser (R17), both shown in the web UI through screen.py.

* VM: QEMU with a disk image and (the first time) an install ISO, its screen on a VNC port of this computer only.
  A tablet device is added so the mouse follows the pointer in the browser.
* Remote browser: on a Linux server, Chromium on a private virtual screen (Xvfb) served by x11vnc. Pages open
  from the server's own network, so blocked or local-only sites work, and nothing from them touches the browser
  you are using. On Windows, run the browser inside the Linux machine instead.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any


def find_tool(names: list[str], extra_dirs: list[Path] = ()) -> str:  # noqa: B006
    for d in extra_dirs:
        for n in names:
            if (d / n).is_file():
                return str(d / n)
    for n in names:
        found = shutil.which(n)
        if found:
            return found
    return ""


def re_safe(value: str, fallback: str) -> str:
    """A safe cloud-init hostname: letters, digits and dashes only."""
    name = re.sub(r"[^a-zA-Z0-9-]", "-", str(value or "")).strip("-").lower()
    return name[:60] or fallback


def accelerator() -> list[str]:
    """QEMU accelerator choices, in the order QEMU should try them.

    Each entry is passed as its own -accel flag. A single value like
    "whpx,kernel-irqchip=off:tcg" is invalid: QEMU reads ":tcg" as part of
    kernel-irqchip's value and refuses to start.
    """
    if sys.platform.startswith("win"):
        return ["whpx,kernel-irqchip=off", "tcg"]
    if sys.platform == "darwin":
        return ["hvf", "tcg"]
    return ["kvm", "tcg"] if os.path.exists("/dev/kvm") else ["tcg"]


class Proc:
    """One background program we started (and stop again)."""

    def __init__(self) -> None:
        self.p: subprocess.Popen[bytes] | None = None

    def running(self) -> bool:
        return self.p is not None and self.p.poll() is None

    def run(self, argv: list[str], env: dict[str, str] | None = None) -> None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                  env={**os.environ, **(env or {})}, creationflags=flags)

    def stop(self) -> None:
        if self.p is not None and self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(8)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        self.p = None


# Unattended install: a ready-made Debian cloud image + a cloud-init NoCloud seed. No ISO to click through.
CLOUD_IMAGE = "https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2"
USER_DATA = """#cloud-config
hostname: homelab-vm
manage_etc_hosts: true
users:
  - default
  - name: homelab
    plain_text_passwd: homelab
    lock_passwd: false
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
ssh_pwauth: true
packages:
  - nginx
runcmd:
  - echo "homelab-vm ready" > /var/www/html/health.txt
  - systemctl enable --now nginx
"""
META_DATA = "instance-id: homelab-vm\nlocal-hostname: homelab-vm\n"


class LinuxVM:
    def __init__(self, folder: Path, port: int = 5911, memory: int = 2048, cpus: int = 2, iso: str = "",
                 disk_gb: int = 24, ssh_port: int = 2222, web_port: int = 8088, cloud_url: str = CLOUD_IMAGE,
                 hostname: str = "homelab-vm", health_text: str = "homelab-vm ready") -> None:
        self.folder, self.port, self.memory, self.cpus, self.iso, self.disk_gb = folder, port, memory, cpus, iso, disk_gb
        self.ssh_port, self.web_port, self.cloud_url = ssh_port, web_port, cloud_url
        self.hostname, self.health_text = re_safe(hostname, "homelab-vm"), str(health_text or "homelab-vm ready")[:120]
        self.proc = Proc()
        self.seed_iso = self.folder / "seed.iso"
        self.install_state: dict[str, Any] = {"stage": "", "progress": 0, "error": "", "ready": False}

    @property
    def disk(self) -> Path:
        return self.folder / "linux.qcow2"

    @property
    def image(self) -> Path:
        return self.folder / "cloud.qcow2"

    def qemu(self) -> str:
        extra = [self.folder.parent / "tools" / "qemu", Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "qemu"]
        return find_tool(["qemu-system-x86_64", "qemu-system-x86_64.exe"], extra)

    def argv(self, qemu: str, installing: bool) -> list[str]:
        # GUI on a loopback VNC port, and a network with the guest's SSH and web server forwarded to loopback only:
        # the WebUI can then check the machine really finished installing by asking http://127.0.0.1:web_port/health.txt.
        fw = f"user,id=hlnet,hostfwd=tcp:127.0.0.1:{self.ssh_port}-:22,hostfwd=tcp:127.0.0.1:{self.web_port}-:80"
        a = [qemu, "-name", "homelab-vm", "-machine", "q35"]
        for accel in accelerator():
            a += ["-accel", accel]
        a += ["-m", str(self.memory), "-smp", str(self.cpus),
              "-drive", f"file={self.disk},format=qcow2,if=virtio", "-vnc", f"127.0.0.1:{self.port - 5900}",
              "-device", "virtio-vga", "-device", "qemu-xhci", "-device", "usb-tablet", "-device", "usb-kbd",
              "-netdev", fw, "-device", "virtio-net-pci,netdev=hlnet"]
        if self.seed_iso.is_file() and not installing:
            # Attach the cloud-init NoCloud seed as a virtio disk, not an IDE CD-ROM.
            # On Windows (WHPX) the guest kernel never sees the IDE CD-ROM, so cloud-init
            # skips NoCloud and the machine boots as "localhost" with no nginx. Virtio
            # disks are already working for the main disk, so the seed is found reliably.
            a += ["-drive", f"file={self.seed_iso},format=raw,if=virtio"]
        if installing and self.iso:
            a += ["-cdrom", self.iso, "-boot", "d"]
        return a

    def user_data(self) -> str:
        """This machine's cloud-init script (hostname and health marker come from the settings)."""
        return (USER_DATA.replace("homelab-vm", self.hostname)
                .replace(f'echo "{self.hostname} ready" > /var/www/html/health.txt',
                         f"echo {json.dumps(self.health_text)} > /var/www/html/health.txt"))

    def meta_data(self) -> str:
        return META_DATA.replace("homelab-vm", self.hostname)

    def port_conflicts(self) -> dict[str, bool]:
        """Are any of the loopback ports this VM needs taken by something else? Checks without connecting."""
        out: dict[str, bool] = {}
        for label, port in (("vnc", self.port), ("ssh", self.ssh_port), ("web", self.web_port)):
            busy = False
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", port))
            except OSError:
                busy = True
            finally:
                s.close()
            out[label] = busy
        return out

    def status(self) -> dict[str, Any]:
        return {"installed": bool(self.qemu()), "disk": self.disk.exists(), "iso": bool(self.iso and Path(self.iso).is_file()),
                "running": self.proc.running(), "port": self.port, "ssh_port": self.ssh_port, "web_port": self.web_port,
                "seed": self.seed_iso.is_file(), "install": dict(self.install_state),
                "hostname": self.hostname, "health_text": self.health_text, "port_conflicts": self.port_conflicts()}

    def check(self) -> dict[str, Any]:
        """WebUI check: has cloud-init finished and is the machine's web server answering?"""
        url = f"http://127.0.0.1:{self.web_port}/health.txt"
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                body = r.read(200).decode("utf-8", "replace").strip()
            ok = self.health_text in body
        except Exception as e:  # noqa: BLE001 - anything from the network here just means "not ready yet"
            ok, body = False, str(e)[:120]
        if ok and not self.install_state["ready"]:
            self.install_state.update({"ready": True, "stage": "ready", "progress": 100})
        return {"ready": ok, "detail": body if ok else "not ready yet", "url": url}

    def _seed(self) -> str:
        """Write the cloud-init NoCloud seed as a small ISO, using whatever the host has."""
        self.folder.mkdir(parents=True, exist_ok=True)
        seed = self.folder / "seed"
        seed.mkdir(exist_ok=True)
        (seed / "user-data").write_text(self.user_data(), encoding="utf-8")
        (seed / "meta-data").write_text(self.meta_data(), encoding="utf-8")
        if self.seed_iso.is_file():
            return ""
        for name, argv in (
            ("xorriso", ["xorriso", "-as", "mkisofs", "-o", str(self.seed_iso), "-V", "cidata", "-J", "-r", str(seed)]),
            ("genisoimage", ["genisoimage", "-quiet", "-o", str(self.seed_iso), "-V", "cidata", "-J", "-r", str(seed)]),
            ("mkisofs", ["mkisofs", "-quiet", "-o", str(self.seed_iso), "-V", "cidata", "-J", "-r", str(seed)]),
        ):
            if find_tool([name]):
                r = subprocess.run(argv, capture_output=True, text=True)
                if r.returncode == 0 and self.seed_iso.is_file():
                    return ""
        try:
            import inspect
            import pycdlib  # installed by tools/vm/install-vm.* (pure python, works on Windows too)
            iso = pycdlib.PyCdlib()
            # pycdlib 1.22 renamed new()'s arguments (volume_identifier -> vol_ident,
            # interlevel -> interchange_level) and dropped PyCdlib.INTERLEVEL. Build the
            # call from the installed signature so older versions keep working too.
            params = inspect.signature(iso.new).parameters
            kw = {}
            for new, old, value in (
                ("interchange_level", "interlevel", 1),
                ("vol_ident", "volume_identifier", "cidata"),
            ):
                kw[new if new in params else old] = value
            if "joliet" in params:
                kw["joliet"] = True
            if "rock_ridge" in params:
                kw["rock_ridge"] = "1.09"
            iso.new(**kw)
            for path, name in (("user-data", "USERDATA"), ("meta-data", "METADATA")):
                data = (seed / path).read_bytes()
                try:
                    iso.add_fp(io.BytesIO(data), len(data), "/" + name, joliet_path="/" + path, rr_name=path)
                except (TypeError, ValueError):  # older builds without joliet / rock ridge enabled
                    iso.add_fp(io.BytesIO(data), len(data), "/" + name)
            iso.write(str(self.seed_iso))
            iso.close()
            return "" if self.seed_iso.is_file() else "couldn't build the cloud-init seed ISO"
        except Exception as e:  # noqa: BLE001
            return f"no way to make the cloud-init seed: {e} (install xorriso/genisoimage or pip install pycdlib)"

    def install(self, timeout: int = 300, download: Any = None) -> dict[str, Any]:
        """Unattended install: fetch a cloud image, seed it, boot it and wait for its web check. Safe to re-run."""
        st = self.install_state
        try:
            st.update({"stage": "checking QEMU", "progress": 5, "error": "", "ready": False})
            qemu = self.qemu()
            img = find_tool(["qemu-img", "qemu-img.exe"], [Path(qemu).parent] if qemu else ())
            if not qemu or not img:
                raise RuntimeError("QEMU and qemu-img are needed: tools/vm/install-vm.sh (or install-vm.ps1) installs them.")
            self.folder.mkdir(parents=True, exist_ok=True)
            if not self.image.is_file():
                st.update({"stage": "downloading the Debian cloud image", "progress": 10})
                get = download or urllib.request.urlopen
                part = self.image.with_name(self.image.name + ".part")   # half a download must not pass for the image
                with get(self.cloud_url, timeout=120) as r, part.open("wb") as f:
                    total = int(r.headers.get("Content-Length") or 0)
                    done = 0
                    while chunk := r.read(1024 * 1024):
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            st["progress"] = 10 + int(done * 40 / total)
                if total and done != total:
                    raise RuntimeError("the download stopped half-way - try again")
                part.replace(self.image)
            if not self.disk.is_file():
                st.update({"stage": "making the disk", "progress": 52})
                new = self.disk.with_name(self.disk.name + ".part")
                shutil.copyfile(self.image, new)
                subprocess.run([img, "resize", str(new), f"{self.disk_gb}G"], check=True, capture_output=True)
                new.replace(self.disk)
            st.update({"stage": "writing the cloud-init seed", "progress": 60})
            problem = self._seed()
            if problem:
                raise RuntimeError(problem)
            st.update({"stage": "starting the machine", "progress": 70})
            self.stop()
            problem = self.start()
            if problem:
                raise RuntimeError(problem)
            st.update({"stage": "waiting for cloud-init (first boot)", "progress": 80})
            waited = self.wait_ready(timeout, tick=lambda p, s: st.update({"stage": s, "progress": p}))
            if waited["ready"]:
                st.update({"stage": "ready", "progress": 100, "ready": True})
                return dict(st)
            raise RuntimeError("the machine started but its web check didn't answer in time - open its screen to see why")
        except Exception as e:  # noqa: BLE001 - the WebUI shows the message, never a 500
            st.update({"stage": "failed", "error": str(e)[:300]})
            return dict(st)

    def start(self) -> str:
        """'' when started, else what is missing."""
        qemu = self.qemu()
        if not qemu:
            return "QEMU isn't installed on the server (winget install SoftwareFreedomConservancy.QEMU, or apt install qemu-system-x86)."
        if self.proc.running():
            return ""
        self.folder.mkdir(parents=True, exist_ok=True)
        if not self.disk.exists():
            img = find_tool(["qemu-img", "qemu-img.exe"], [Path(qemu).parent])
            if not img:
                return "qemu-img is missing next to QEMU."
            # before the empty disk is made: left behind, it would be booted (and kept by "install") the next time
            if not (self.iso and Path(self.iso).is_file()):
                return "Put an install ISO of a Linux you like (Debian, Ubuntu, Mint) on the server and set [vm] iso = \"path\" in config.toml."
            subprocess.run([img, "create", "-f", "qcow2", str(self.disk), f"{self.disk_gb}G"], check=True, capture_output=True)
            installing = True
        else:
            installing = False
        self.proc.run(self.argv(qemu, installing))
        return ""

    def stop(self) -> None:
        self.proc.stop()

    def snapshot(self, name: str = "") -> dict[str, Any]:
        """Keep a named copy of the current disk before trying something risky (no machine is stopped)."""
        if not self.disk.is_file():
            return {"error": "there is no VM disk to snapshot yet"}
        label = re_safe(name or time.strftime("%Y%m%d-%H%M"), "manual")
        dst = self.folder / f"snap-{label}-{int(time.time())}.qcow2"
        try:
            shutil.copy2(self.disk, dst)
        except OSError as e:
            return {"error": f"could not take a snapshot: {e}"}
        return {"snapshot": dst.name, "size": dst.stat().st_size, "disk": self.disk.name}

    def config_view(self) -> dict[str, Any]:
        """Just the settings a person needs to see, for the WebUI / `python vm.py config`."""
        return {"folder": str(self.folder), "port": self.port, "ssh_port": self.ssh_port, "web_port": self.web_port,
                "memory_mb": self.memory, "cpus": self.cpus, "disk_gb": self.disk_gb, "disk": self.disk.name,
                "hostname": self.hostname, "health_text": self.health_text, "cloud_image": self.cloud_url,
                "installed": bool(self.qemu()), "seed": self.seed_iso.is_file()}

    def wait_ready(self, timeout: int = 300, interval: float = 2.0, tick: Any = None) -> dict[str, Any]:
        """Wait for cloud-init's web marker, reporting progress through `tick(progress, stage)` if given."""
        end = time.time() + max(1, timeout)
        while time.time() < end:
            r = self.check()
            if r["ready"]:
                return {"ready": True, "detail": r["detail"]}
            if tick is not None:
                left = max(0, end - time.time())
                tick(int(80 + 19 * (1 - left / max(1, timeout))), f"waiting for cloud-init ({int(left)}s left)")
            time.sleep(max(0.1, interval))
        return {"ready": False, "detail": self.check()["detail"]}

    def list_snapshots(self) -> dict[str, Any]:
        """Snapshots and kept-old disks, newest first, with sizes - for a 'restore points' list."""
        rows = []
        for p in self.folder.glob("snap-*.qcow2"):
            rows.append({"name": p.name, "size": p.stat().st_size, "made": int(p.stat().st_mtime), "kind": "snapshot"})
        for p in self.folder.glob("old-*.qcow2"):
            rows.append({"name": p.name, "size": p.stat().st_size, "made": int(p.stat().st_mtime), "kind": "old disk"})
        rows.sort(key=lambda r: r["made"], reverse=True)
        return {"snapshots": rows, "count": len(rows)}

    def reset(self, timeout: int = 300, download: Any = None) -> dict[str, Any]:
        """Start over: stop the machine, keep the old disk beside the new one, then install again.
        Nothing is deleted, so an old VM can still be recovered by hand."""
        self.stop()
        if self.disk.is_file():
            older = self.folder / f"old-{int(time.time())}-{self.disk.name}"
            try:
                self.disk.rename(older)
            except OSError as e:
                return {"stage": "failed", "progress": 0, "ready": False, "error": f"could not keep the old disk: {e}"}
        self.seed_iso.unlink(missing_ok=True)
        return self.install(timeout=timeout, download=download)


class RemoteBrowser:
    """Chromium on a private virtual screen (Linux servers)."""

    DISPLAY = ":77"

    def __init__(self, folder: Path, port: int = 5912, size: str = "1280x800") -> None:
        self.folder, self.port, self.size = folder, port, size
        self.procs = [Proc(), Proc(), Proc()]

    def tools(self) -> dict[str, str]:
        return {"xvfb": find_tool(["Xvfb"]), "vnc": find_tool(["x11vnc"]),
                "browser": find_tool(["chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "firefox"])}

    def status(self) -> dict[str, Any]:
        t = self.tools()
        return {"supported": sys.platform.startswith("linux"), "installed": all(t.values()), "running": self.procs[2].running(), "port": self.port}

    def start(self, url: str = "about:blank") -> str:
        if not sys.platform.startswith("linux"):
            return "The remote browser runs on a Linux server. On Windows, open the browser inside the Linux machine."
        t = self.tools()
        if not all(t.values()):
            return "Install Xvfb, x11vnc and a browser on the server (apt install xvfb x11vnc firefox)."
        if self.procs[2].running():
            return ""
        self.folder.mkdir(parents=True, exist_ok=True)
        self.procs[0].run([t["xvfb"], self.DISPLAY, "-screen", "0", f"{self.size}x24", "-nolisten", "tcp"])
        self.procs[1].run([t["vnc"], "-display", self.DISPLAY, "-localhost", "-rfbport", str(self.port), "-nopw", "-forever", "-shared", "-quiet"])
        w, h = self.size.split("x")
        if Path(t["browser"]).name.startswith("firefox"):  # Firefox (Mozilla's .deb; Ubuntu's chromium is a snap that won't start here)
            prof = self.folder / "profile-firefox"
            prof.mkdir(parents=True, exist_ok=True)
            self.procs[2].run([t["browser"], "--profile", str(prof), "--no-remote", f"--width={w}", f"--height={h}", url],
                              env={"DISPLAY": self.DISPLAY, "MOZ_DISABLE_CONTENT_SANDBOX": "0"})
        else:
            self.procs[2].run([t["browser"], f"--user-data-dir={self.folder / 'profile'}", "--no-first-run", "--disable-gpu",
                               f"--window-size={w},{h}", "--window-position=0,0", url], env={"DISPLAY": self.DISPLAY})
        return ""

    def stop(self) -> None:
        for p in reversed(self.procs):
            p.stop()


def main(argv: list[str] | None = None) -> int:
    """Small command line so the VM can be driven without the WebUI:
    python vm.py status | check | install | reset | start | stop [--folder DIR] [--port N] [--json]
    """
    p = argparse.ArgumentParser(description="Homelab Linux VM (QEMU + cloud-init)")
    p.add_argument("action", choices=("status", "check", "install", "reset", "snapshot", "config", "start", "stop"))
    p.add_argument("--folder", default="", help="where the VM disk lives (default: ./vm)")
    p.add_argument("--port", type=int, default=5911, help="loopback VNC port")
    p.add_argument("--hostname", default="homelab-vm", help="host name cloud-init gives the machine")
    p.add_argument("--health-text", default="homelab-vm ready", help="text the VM's web check looks for")
    p.add_argument("--name", default="", help="name for `snapshot`")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    a = p.parse_args(argv)
    folder = Path(a.folder).expanduser() if a.folder else Path(__file__).resolve().parent / "vm"
    v = LinuxVM(folder, port=a.port, hostname=a.hostname, health_text=a.health_text)
    result: Any
    if a.action == "status":
        result = v.status()
    elif a.action == "check":
        result = v.check()
    elif a.action == "install":
        result = v.install()
    elif a.action == "reset":
        result = v.reset()
    elif a.action == "snapshot":
        result = v.snapshot(a.name)
    elif a.action == "config":
        result = v.config_view()
    elif a.action == "start":
        result = {"problem": v.start() or ""}
    else:
        v.stop()
        result = {"stopped": True}
    print(json.dumps(result, indent=2, default=str) if a.json else
          "\n".join(f"{k}: {val}" for k, val in result.items()))
    return 0 if not (isinstance(result, dict) and result.get("error")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
