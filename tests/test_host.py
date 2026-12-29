from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import host
from app.main import app
from tests.conftest import insert_guest, make_token

client = TestClient(app)


def test_get_host_requires_auth():
    resp = client.get("/api/host")
    assert resp.status_code == 401


def test_get_host(tmp_path):
    token = make_token(["vm-operator"])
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
    assert isinstance(body["network_interfaces"], list)
    if body["network_interfaces"]:
        assert isinstance(body["network_interfaces"][0]["used_by"], list)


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


def test_list_disks_parses_geom_output(monkeypatch, db_session):
    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)

    disks = host.list_disks(db_session)

    assert [d.device for d in disks] == ["da0", "nda0"]  # sorted, cd0 excluded
    nvme = next(d for d in disks if d.device == "nda0")
    assert nvme.bus == "nvme"
    assert nvme.rotational is False
    assert nvme.size_bytes == 512110190592
    assert nvme.used_by == []

    sata = next(d for d in disks if d.device == "da0")
    assert sata.bus == "sata"  # "ATA " descr prefix behind an HBA
    assert sata.rotational is True


def test_list_disks_empty_on_command_failure(monkeypatch, db_session):
    monkeypatch.setattr(host.subprocess, "run", lambda *a, **k: _FakeCompleted("", returncode=1))

    assert host.list_disks(db_session) == []


def test_list_disks_reports_used_by_passthrough_guest(tmp_path, db_session, monkeypatch):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session,
        "web1",
        datastore_path=tmp_path,
        disks=[{"type": "virtio-blk", "dev": "custom", "name": "/dev/da0p1"}],
    )

    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)

    disks = host.list_disks(db_session)

    sata = next(d for d in disks if d.device == "da0")
    assert sata.used_by == ["web1"]
    nvme = next(d for d in disks if d.device == "nda0")
    assert nvme.used_by == []


def test_list_disks_resolves_diskid_alias_to_physical_disk(tmp_path, db_session, monkeypatch):
    # Mirrors real-world passthrough: vm-bhyve/bhyve configs commonly
    # point at the stable "/dev/diskid/DISK-..." alias rather than a bare
    # "/dev/daN" path, specifically because it survives device renumbering.
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    insert_guest(
        db_session,
        "web1",
        datastore_path=tmp_path,
        disks=[{"type": "virtio-blk", "dev": "custom", "name": "/dev/diskid/DISK-WD-WXB1HB4UKRLP"}],
    )

    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)

    disks = host.list_disks(db_session)

    sata = next(d for d in disks if d.device == "da0")
    assert sata.used_by == ["web1"]


def test_list_disks_excludes_zpool_member_via_used_by(monkeypatch, db_session):
    def fake_run(argv, **kwargs):
        if argv[0] == "glabel":
            return _FakeCompleted(_GLABEL_OUTPUT)
        if argv[0] == "zpool":
            return _FakeCompleted(_ZPOOL_OUTPUT)
        return _FakeCompleted(_GEOM_OUTPUT)

    monkeypatch.setattr(host.subprocess, "run", fake_run)

    disks = host.list_disks(db_session)

    sata = next(d for d in disks if d.device == "da0")
    assert sata.used_by == ["zpool:zroot"]
    nvme = next(d for d in disks if d.device == "nda0")
    assert nvme.used_by == []


def test_list_disks_resolves_diskid_zpool_member(monkeypatch, db_session):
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

    disks = host.list_disks(db_session)

    sata = next(d for d in disks if d.device == "da0")
    assert sata.used_by == ["zpool:zroot"]


def test_list_network_interfaces_excludes_loopback_own_bridges_and_taps(monkeypatch, db_session):
    from app.vmbhyve.switches import Switch

    fake_switch = Switch(
        name="public",
        type="standard",
        bridge="vm-public",
        ports=["igb0"],
        vlan=None,
        addr=None,
        mtu=None,
        in_use_by=[],
    )
    monkeypatch.setattr(host.switches, "list_switches", lambda session, paths: [fake_switch])

    def fake_run(argv, **kwargs):
        if argv == ["ifconfig", "-l"]:
            return _FakeCompleted("lo0 igb0 igb1 tap0 vm-public\n")
        if argv == ["ifconfig", "vm-public"]:
            return _FakeCompleted(
                "vm-public: flags=...\n\tmember: igb0 flags=...\n\tmember: tap0 flags=...\n"
            )
        if argv == ["ifconfig", "igb0"]:
            return _FakeCompleted("igb0: flags=...\n\tether 3c:ec:ef:47:ba:34\n")
        if argv == ["ifconfig", "igb1"]:
            return _FakeCompleted("igb1: flags=...\n\tether 3c:ec:ef:47:ba:35\n")
        return _FakeCompleted("")

    monkeypatch.setattr(host.subprocess, "run", fake_run)

    interfaces = host.list_network_interfaces(db_session, [])

    # lo0 (loopback), vm-public (bhyad's own bridge), tap0 (a guest tap)
    # are all excluded — only real candidate uplinks remain.
    assert [i.name for i in interfaces] == ["igb0", "igb1"]
    igb0 = next(i for i in interfaces if i.name == "igb0")
    assert igb0.mac == "3c:ec:ef:47:ba:34"
    assert igb0.used_by == ["switch:public"]
    igb1 = next(i for i in interfaces if i.name == "igb1")
    assert igb1.used_by == []


def test_list_network_interfaces_empty_on_command_failure(monkeypatch, db_session):
    monkeypatch.setattr(host.switches, "list_switches", lambda session, paths: [])
    monkeypatch.setattr(host.subprocess, "run", lambda *a, **k: _FakeCompleted("", returncode=1))

    assert host.list_network_interfaces(db_session, []) == []


def test_resolve_stable_path_prefers_diskid_alias(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)
    assert host.resolve_stable_path("da0") == "/dev/diskid/DISK-WD-WXB1HB4UKRLP"


def test_resolve_stable_path_falls_back_to_bare_device(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", _fake_subprocess_run)
    assert host.resolve_stable_path("nda0") == "/dev/nda0"


_ZFS_LIST_OUTPUT = (
    "zroot\t/zroot\n"
    "zroot/ROOT\tnone\n"
    "zroot/ROOT/default\t/\n"
    "zroot/home/ntai\t/home/ntai\n"
    "zroot/var/log\t/var/log\n"
    "zfssd1\t/zfssd1\n"
    "zfssd1/vms\t/zfssd1/vms\n"
    "zfssd1/pg_data\t/var/db/postgres/data\n"
    "backup1\t/backup1\n"
)


def test_list_zfs_datasets_filters_system_pool_and_paths(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", lambda *a, **k: _FakeCompleted(_ZFS_LIST_OUTPUT))

    datasets = host.list_zfs_datasets()

    assert [d.name for d in datasets] == ["zfssd1", "zfssd1/vms", "backup1"]
    assert next(d for d in datasets if d.name == "zfssd1/vms").mountpoint == "/zfssd1/vms"


def test_list_zfs_datasets_empty_on_command_failure(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", lambda *a, **k: _FakeCompleted("", returncode=1))

    assert host.list_zfs_datasets() == []


def test_get_zfs_datasets(monkeypatch):
    monkeypatch.setattr(host.subprocess, "run", lambda *a, **k: _FakeCompleted(_ZFS_LIST_OUTPUT))
    token = make_token(["vm-operator"])
    resp = client.get("/api/host/zfs-datasets", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert [d["name"] for d in resp.json()] == ["zfssd1", "zfssd1/vms", "backup1"]


def test_list_directory_entries_lists_subdirectories_only(tmp_path):
    (tmp_path / "sub1").mkdir()
    (tmp_path / "sub2").mkdir()
    (tmp_path / "afile.txt").write_text("x")

    listing = host.list_directory_entries(str(tmp_path))

    assert listing.path == str(tmp_path)
    assert [e.name for e in listing.entries] == ["sub1", "sub2"]
    assert listing.entries[0].path == str(tmp_path / "sub1")


def test_list_directory_entries_excludes_files_by_default(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "disk0.img").write_bytes(b"x")

    listing = host.list_directory_entries(str(tmp_path))

    assert [e.name for e in listing.entries] == ["sub"]


def test_list_directory_entries_includes_files_when_requested(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "disk0.img").write_bytes(b"x")

    listing = host.list_directory_entries(str(tmp_path), include_files=True)

    assert [(e.name, e.is_dir) for e in listing.entries] == [("sub", True), ("disk0.img", False)]


def test_list_directory_entries_defaults_to_root():
    listing = host.list_directory_entries(None)
    assert listing.path == "/"


def test_list_directory_entries_rejects_relative_path():
    with pytest.raises(host.BrowseError, match="absolute"):
        host.list_directory_entries("relative/path")


def test_list_directory_entries_resolves_zfs_datastore_spec(tmp_path, monkeypatch):
    # settings.vm_dirs stores vm-bhyve datastore specs like "zfs:pool/vm",
    # not filesystem paths — the directory-picker opens straight to one of
    # these (e.g. a new VM's default disk location), so browsing must
    # resolve it first rather than rejecting it as "not absolute".
    (tmp_path / "sub").mkdir()
    monkeypatch.setattr(host, "resolve_datastore_path", lambda spec: tmp_path)

    listing = host.list_directory_entries("zfs:zfssd1/vms")

    assert listing.path == str(tmp_path)
    assert [e.name for e in listing.entries] == ["sub"]


def test_list_directory_entries_rejects_unresolvable_zfs_spec(monkeypatch):
    monkeypatch.setattr(host, "resolve_datastore_path", lambda spec: None)
    with pytest.raises(host.BrowseError, match="does not resolve"):
        host.list_directory_entries("zfs:no/such/dataset")


def test_list_directory_entries_rejects_nonexistent_path(tmp_path):
    with pytest.raises(host.BrowseError):
        host.list_directory_entries(str(tmp_path / "nope"))


def test_list_directory_entries_rejects_file_path(tmp_path):
    f = tmp_path / "afile.txt"
    f.write_text("x")
    with pytest.raises(host.BrowseError, match="not a directory"):
        host.list_directory_entries(str(f))


def test_api_browse_requires_operator(tmp_path):
    token = make_token(["vm-viewer"])
    resp = client.get(
        "/api/host/browse", params={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_api_browse_lists_subdirectories(tmp_path):
    (tmp_path / "sub").mkdir()
    token = make_token(["vm-operator"])
    resp = client.get(
        "/api/host/browse", params={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["path"] == str(tmp_path)
    assert body["parent"] == str(tmp_path.parent)
    assert [e["name"] for e in body["entries"]] == ["sub"]


def test_api_browse_include_files(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "disk0.img").write_bytes(b"x")
    token = make_token(["vm-operator"])
    resp = client.get(
        "/api/host/browse",
        params={"path": str(tmp_path), "include_files": "true"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    entries = resp.json()["entries"]
    assert [(e["name"], e["is_dir"]) for e in entries] == [("sub", True), ("disk0.img", False)]


def test_api_browse_rejects_bad_path():
    token = make_token(["vm-operator"])
    resp = client.get(
        "/api/host/browse",
        params={"path": "/no/such/directory"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 400


def test_create_directory_makes_subdirectory(tmp_path):
    entry = host.create_directory(str(tmp_path), "newdir")
    assert entry.name == "newdir"
    assert entry.path == str(tmp_path / "newdir")
    assert (tmp_path / "newdir").is_dir()


def test_create_directory_rejects_existing_name(tmp_path):
    (tmp_path / "existing").mkdir()
    with pytest.raises(host.BrowseError, match="already exists"):
        host.create_directory(str(tmp_path), "existing")


def test_create_directory_rejects_nonexistent_parent(tmp_path):
    with pytest.raises(host.BrowseError):
        host.create_directory(str(tmp_path / "nope"), "newdir")


def test_create_directory_resolves_zfs_datastore_spec(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "resolve_datastore_path", lambda spec: tmp_path)

    entry = host.create_directory("zfs:zfssd1/vms", "newdir")

    assert entry.path == str(tmp_path / "newdir")
    assert (tmp_path / "newdir").is_dir()


def test_create_directory_rejects_path_separators_in_name(tmp_path):
    with pytest.raises(host.BrowseError, match="not a valid directory name"):
        host.create_directory(str(tmp_path), "a/b")


def test_api_make_directory_requires_operator(tmp_path):
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/host/browse",
        json={"parent": str(tmp_path), "name": "newdir"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_api_make_directory_creates_and_lists(tmp_path):
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/host/browse",
        json={"parent": str(tmp_path), "name": "newdir"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    assert resp.json() == {"name": "newdir", "path": str(tmp_path / "newdir"), "is_dir": True}

    resp = client.get(
        "/api/host/browse", params={"path": str(tmp_path)}, headers={"Authorization": f"Bearer {token}"}
    )
    assert [e["name"] for e in resp.json()["entries"]] == ["newdir"]
