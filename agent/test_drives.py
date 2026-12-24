"""The drive list follows the machine; no address is registered twice (python test_drives.py)."""
import collections, glob, re, tempfile, types
from pathlib import Path
import drives

P = lambda dev, at, fs="ext4", opts="rw": types.SimpleNamespace(device=dev, mountpoint=at, fstype=fs, opts=opts)  # noqa: E731
row = lambda m: {"m": m, "p": 1, "t": 1}  # noqa: E731
names = lambda parts: [r["m"] for r in drives.pick(parts, row)]  # noqa: E731


def test_thinkcentre():
    parts = [P("/dev/nvme0n1p2", "/"), P("/dev/nvme0n1p3", "/fast"), P("/dev/nvme0n1p1", "/boot"), P("/dev/nvme0n1p0", "/boot/efi", "vfat"),
             P("/dev/sda1", "/hdd"), P("/dev/sda1", "/home"), P("/dev/sdb1", "/run/media/owner/BackupPen"), P("/dev/loop1", "/snap/x", "squashfs")]
    assert names(parts) == ["/", "/fast", "/boot", "/home", "/run/media/owner/BackupPen"]
    assert [drives.label(m, wsl=False) for m in names(parts)] == ["System", "Fast SSD", "Start-up partition", "Home disk", "USB: BackupPen"]


def test_laptop():
    parts = [P("/dev/sdb", "/usr/src/linux-headers-6.18"), P("/dev/sdd", "/mnt/wslg/distro"), P("/dev/sdd", "/"), P("/dev/sdd", "/var/lib/docker")]
    assert names(parts) == ["/"] and drives.label("/", wsl=True) == "Homelab disk" and drives.label("/mnt/d", wsl=True) == "Windows D:"
    assert drives.label("/mnt/d", wsl=False) == "d"
    m = "C:\\134 /mnt/c 9p rw 0 0\nD:\\134 /mnt/d 9p rw 0 0\ndrivers /usr/lib/wsl/drivers 9p ro 0 0\n/dev/sdx /mnt/e ext4 rw 0 0\n"
    assert drives.windows_mounts(m) == ["/mnt/c", "/mnt/d"]


def test_safebox_copy_on_the_same_disk():
    with tempfile.TemporaryDirectory() as d:
        a, b = Path(d, "a"), Path(d, "b"); a.mkdir(); b.mkdir()
        assert not drives.two_disks(a, b) and not drives.two_disks(a, Path(d, "none"))


def test_no_address_twice():
    """/v1/sync sat on a helper function too, which then answered "false" to every phone (2026-12-06 to 12-19)."""
    seen = collections.defaultdict(list)
    for f in glob.glob(str(Path(__file__).parent / "*.py")):
        if not Path(f).name.startswith("test_"):
            for m in re.finditer(r'^@app\.(get|post|put|delete|patch)\("([^"]+)"', Path(f).read_text(errors="replace"), re.M):
                seen[m.groups()].append(Path(f).name)
    assert not {k: v for k, v in seen.items() if len(v) > 1}
    assert re.search(r'@app\.get\("/v1/sync"[^\n]*\nasync def sync\(', (Path(__file__).parent / "routes_status.py").read_text())


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
