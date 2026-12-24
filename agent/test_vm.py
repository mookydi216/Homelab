"""vm.py: the QEMU command line, the status of a missing setup, the browser's tool check."""
from pathlib import Path
import tempfile

import vm


def test_qemu_argv_is_local_only_with_a_tablet():
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm", port=5911, iso="/isos/debian.iso")
    a = v.argv("qemu-system-x86_64", installing=True)
    assert "127.0.0.1:11" in a and "usb-tablet" in a and "-cdrom" in a and "/isos/debian.iso" in a
    assert "-cdrom" not in v.argv("qemu", installing=False)
    assert all("0.0.0.0" not in x for x in a)
    # Each accelerator must be its own -accel value; "off:tcg" is a QEMU syntax error.
    assert all("off:tcg" not in x for x in a)
    assert isinstance(vm.accelerator(), list) and vm.accelerator()


def test_status_when_nothing_is_set_up(monkeypatch=None):
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm")
    s = v.status()
    assert s["running"] is False and s["disk"] is False and s["port"] == 5911


def test_browser_reports_what_is_missing():
    b = vm.RemoteBrowser(Path(tempfile.mkdtemp()))
    s = b.status()
    assert set(s) == {"supported", "installed", "running", "port"} and s["running"] is False


def test_unattended_vm_forwards_only_to_loopback_and_attaches_the_seed():
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm", port=5911, ssh_port=2222, web_port=8088)
    a = v.argv("qemu-system-x86_64", installing=False)
    joined = " ".join(a)
    assert "hostfwd=tcp:127.0.0.1:2222-:22" in joined and "hostfwd=tcp:127.0.0.1:8088-:80" in joined
    assert "0.0.0.0" not in joined and "127.0.0.1:11" in a
    v.folder.mkdir(parents=True, exist_ok=True)
    v.seed_iso.write_bytes(b"iso")
    seed = [x for x in v.argv("qemu", installing=False) if "seed.iso" in x]
    assert seed and "if=virtio" in seed[0]  # an IDE CD-ROM seed is invisible under WHPX
    assert v.status()["seed"] is True and "install" in v.status()


def test_webui_check_reads_the_cloud_init_marker():
    import urllib.request as u
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm")
    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1): return b"homelab-vm ready\n"
    real = u.urlopen
    u.urlopen = lambda *a, **k: Resp()
    try:
        assert v.check()["ready"] is True
        assert v.install_state == {"stage": "ready", "progress": 100, "error": "", "ready": True}
    finally:
        u.urlopen = real


def test_seed_is_written_from_cloud_init(monkeypatch=None):
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm")
    real_find, real_run = vm.find_tool, vm.subprocess.run
    class R:
        returncode = 0
        stdout = stderr = ""
    vm.find_tool = lambda names, extra_dirs=(): "/fake/xorriso" if "xorriso" in names else real_find(names, extra_dirs)
    def fake_run(argv, **kw):
        v.seed_iso.write_bytes(b"ISO")
        return R()
    vm.subprocess.run = fake_run
    try:
        assert v._seed() == ""
        assert "#cloud-config" in (v.folder / "seed" / "user-data").read_text(encoding="utf-8")
        assert "homelab-vm" in (v.folder / "seed" / "meta-data").read_text(encoding="utf-8")
        assert v.seed_iso.read_bytes() == b"ISO"
    finally:
        vm.find_tool, vm.subprocess.run = real_find, real_run


def test_start_without_iso_leaves_no_empty_disk_and_half_an_image_is_not_used():
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm")
    real_find = vm.find_tool
    vm.find_tool = lambda names, extra_dirs=(): "/fake/" + names[0]
    class Half:
        headers = {"Content-Length": "100"}
        parts = [b"x" * 40]
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1): return self.parts.pop() if self.parts else b""
    try:
        assert "ISO" in v.start() and not v.disk.exists()
        assert "half-way" in v.install(download=lambda *a, **k: Half())["error"]
        assert not v.image.exists() and not v.disk.exists()
    finally:
        vm.find_tool = real_find


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} vm tests passed")
