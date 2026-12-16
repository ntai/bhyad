from __future__ import annotations

from fastapi.testclient import TestClient

from app import host
from app.main import app
from tests.conftest import make_token

client = TestClient(app)


def test_get_host_requires_auth():
    resp = client.get("/api/host")
    assert resp.status_code == 401


def test_get_host(tmp_path):
    token = make_token(["vm-viewer"])
    resp = client.get("/api/host", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["hostname"]
    assert body["os"]
    assert len(body["load_average"]) == 3
    assert body["cpu_count"] > 0
    assert isinstance(body["datastores"], list)
    assert body["datastores"][0]["path"]
    assert body["datastores"][0]["total_bytes"] >= 0
    assert isinstance(body["disks"], list)
    if body["disks"]:
        assert isinstance(body["disks"][0]["used_by"], list)


_GEOM_OUTPUT = """\
Geom name: nda0
Providers:
1. Name: nda0
   Mediasize: 512110190592 (477G)
   Sectorsize: 512
   Mode: r2w2e3
   descr: KXG50ZNV512G NVMe TOSHIBA 512GB
   rotationrate: 0
   fwsectors: 0
   fwheads: 0

Geom name: da0
Providers:
1. Name: da0
   Mediasize: 6001175126016 (5.5T)
   Sectorsize: 512
   descr: ATA WDC WD60EFRX-68L
   rotationrate: 5700
   fwsectors: 63
   fwheads: 255

Geom name: cd0
Providers:
1. Name: cd0
   Mediasize: 0 (0B)
   Sectorsize: 2048
   Mode: r0w0e0
   descr: JetKVM Virtual Media
   rotationrate: unknown
   fwsectors: 0
   fwheads: 0
"""


_GLABEL_OUTPUT = """\
                       Name  Status  Components
diskid/DISK-WD-WXB1HB4UKRLP     N/A  da0
                 gpt/efi0     N/A  nda0p1
"""


class _FakeCompleted:
    def __init__(self, stdout: str, returncode: int = 0):
        self.stdout = stdout
        self.returncode = returncode


def _fake_subprocess_run(argv, **kwargs):
    if argv[0] == "glabel":
        return _FakeCompleted(_GLABEL_OUTPUT)
    if argv[0] == "zpool":
        return _FakeCompleted("")
    return _FakeCompleted(_GEOM_OUTPUT)


_ZPOOL_OUTPUT = """\
  pool: zroot
 state: ONLINE
config:

	NAME        STATE     READ WRITE CKSUM
	zroot       ONLINE       0     0     0
	  mirror-0  ONLINE       0     0     0
	    da0     ONLINE       0     0     0

errors: No known data errors
"""


def test_list_disks_parses_geom_output(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)

    disks = host.list_disks([])

    assert [d.device for d in disks] == ["da0", "nda0"]  # sorted, cd0 excluded
    nvme = next(d for d in disks if d.device == "nda0")
    assert nvme.bus == "nvme"
    assert nvme.rotational is False
    assert nvme.size_bytes == 512110190592
    assert nvme.used_by == []

    sata = next(d for d in disks if d.device == "da0")
    assert sata.bus == "sata"  # "ATA " descr prefix behind an HBA
    assert sata.rotational is True


def test_list_disks_empty_on_command_failure(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", lambda *a, **k: _FakeCompleted("", returncode=1))

    assert host.list_disks([]) == []


def test_list_disks_reports_used_by_passthrough_guest(tmp_path, monkeypatch):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    (guest_dir / "web1.conf").write_text(
        'cpu="2"\nmemory="1G"\n'
        'disk0_type="virtio-blk"\ndisk0_dev="custom"\ndisk0_name="/dev/da0p1"\n'
    )

    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)

    disks = host.list_disks([tmp_path])

    sata = next(d for d in disks if d.device == "da0")
    assert sata.used_by == ["web1"]
    nvme = next(d for d in disks if d.device == "nda0")
    assert nvme.used_by == []


def test_list_disks_resolves_diskid_alias_to_physical_disk(tmp_path, monkeypatch):
    # Mirrors real-world passthrough: vm-bhyve/bhyve configs commonly
    # point at the stable "/dev/diskid/DISK-..." alias rather than a bare
    # "/dev/daN" path, specifically because it survives device renumbering.
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    (guest_dir / "web1.conf").write_text(
        'cpu="2"\nmemory="1G"\n'
        'disk0_type="virtio-blk"\ndisk0_dev="custom"\n'
        'disk0_name="/dev/diskid/DISK-WD-WXB1HB4UKRLP"\n'
    )

    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)

    disks = host.list_disks([tmp_path])

    sata = next(d for d in disks if d.device == "da0")
    assert sata.used_by == ["web1"]


def test_list_disks_excludes_zpool_member_via_used_by(monkeypatch):
    def fake_run(argv, **kwargs):
        if argv[0] == "glabel":
            return _FakeCompleted(_GLABEL_OUTPUT)
        if argv[0] == "zpool":
            return _FakeCompleted(_ZPOOL_OUTPUT)
        return _FakeCompleted(_GEOM_OUTPUT)

    monkeypatch.setattr(host.subprocess, "run", fake_run)

    disks = host.list_disks([])

    sata = next(d for d in disks if d.device == "da0")
    assert sata.used_by == ["zpool:zroot"]
    nvme = next(d for d in disks if d.device == "nda0")
    assert nvme.used_by == []


def test_list_disks_resolves_diskid_zpool_member(monkeypatch):
    # zpool status sometimes shows a pool's device as its diskid GEOM
    # label (optionally with a trailing partition suffix) rather than
    # the bare device name — must still resolve back to "da0".
    zpool_output = _ZPOOL_OUTPUT.replace("da0    ", "diskid/DISK-WD-WXB1HB4UKRLPp4")

    def fake_run(argv, **kwargs):
        if argv[0] == "glabel":
            return _FakeCompleted(_GLABEL_OUTPUT)
        if argv[0] == "zpool":
            return _FakeCompleted(zpool_output)
        return _FakeCompleted(_GEOM_OUTPUT)

    monkeypatch.setattr(host.subprocess, "run", fake_run)

    disks = host.list_disks([])

    sata = next(d for d in disks if d.device == "da0")
    assert sata.used_by == ["zpool:zroot"]


def test_resolve_stable_path_prefers_diskid_alias(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)
    assert host.resolve_stable_path("da0") == "/dev/diskid/DISK-WD-WXB1HB4UKRLP"


def test_resolve_stable_path_falls_back_to_bare_device(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)
    assert host.resolve_stable_path("nda0") == "/dev/nda0"
