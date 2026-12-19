from __future__ import annotations

import pytest

from app.vmbhyve import bhyve


@pytest.fixture
def firmware_dir(tmp_path, monkeypatch):
    fw = tmp_path / "uefi-firmware"
    fw.mkdir()
    (fw / "BHYVE_UEFI.fd").write_bytes(b"code")
    (fw / "BHYVE_UEFI_VARS.fd").write_bytes(b"vars")
    monkeypatch.setattr(bhyve, "_UEFI_FIRMWARE_DIR", fw)
    return fw


def test_rejects_non_uefi_loader(tmp_path, firmware_dir):
    config = {"loader": "bhyveload", "cpu": "1", "memory": "512M"}
    with pytest.raises(bhyve.LaunchPlanError, match="loader"):
        bhyve.build_plan("g1", tmp_path, tmp_path, config)


def test_rejects_missing_cpu_or_memory(tmp_path, firmware_dir):
    config = {"loader": "uefi", "cpu": "1"}
    with pytest.raises(bhyve.LaunchPlanError, match="cpu"):
        bhyve.build_plan("g1", tmp_path, tmp_path, config)


def test_plan_matches_real_immich_guest_config(tmp_path, firmware_dir, monkeypatch):
    # Values copied verbatim from this host's actual /zfssd1/vms/immich/immich.conf
    guest_dir = tmp_path / "immich"
    guest_dir.mkdir()
    monkeypatch.setattr(bhyve, "find_available_vnc_port", lambda start=5900, limit=200: 5900)
    config = {
        "loader": "uefi",
        "graphics": "yes",
        "graphics_res": "1920x1200",
        "xhci_mouse": "yes",
        "cpu": "4",
        "memory": "6G",
        "disk0_type": "virtio-blk",
        "disk0_name": "disk0.img",
        "uuid": "332390e7-e810-11f0-ba4c-3cecefc53cf5",
        "disk1_type": "virtio-blk",
        "disk1_dev": "custom",
        "disk1_name": "/dev/diskid/DISK-WD-WXB1HB4UKRLP",
        "network0_type": "virtio-net",
        "network0_switch": "public",
        "network0_mac": "58:9c:fc:0c:53:47",
        "uefi_vars": "yes",
    }

    plan = bhyve.build_plan("immich", guest_dir, tmp_path, config)

    assert plan.uuid == "332390e7-e810-11f0-ba4c-3cecefc53cf5"
    assert not plan.uuid_generated
    assert plan.mac_updates == {}
    assert plan.devices == [
        "-s 0,hostbridge",
        "-s 31,lpc",
        f"-s 4:0,virtio-blk,{guest_dir / 'disk0.img'}",
        "-s 5:0,virtio-blk,/dev/diskid/DISK-WD-WXB1HB4UKRLP",
    ]
    assert [n.switch for n in plan.networks] == ["public"]
    assert plan.networks[0].slot == 6
    assert plan.networks[0].mac == "58:9c:fc:0c:53:47"
    assert plan.fbuf_device == "-s 7:0,fbuf,tcp=0.0.0.0:5900,w=1920,h=1200"
    assert plan.mouse_device == "-s 8:0,xhci,tablet"
    assert "-U" in plan.opts and plan.uuid in plan.opts

    bootrom_arg = plan.opts[plan.opts.index("-l") + 1]
    vars_path = guest_dir / "uefi-vars.fd"
    assert bootrom_arg == f"bootrom,{firmware_dir / 'BHYVE_UEFI.fd'},{vars_path}"
    assert vars_path.read_bytes() == b"vars"

    assert plan.com_args == ["-l", "com1,/dev/nmdm-immich.1A"]
    assert plan.console_lines == ["vnc=0.0.0.0:5900", "com1=/dev/nmdm-immich.1B"]


def test_wait_for_vnc_appends_wait_to_fbuf(tmp_path, firmware_dir, monkeypatch):
    guest_dir = tmp_path / "g1"
    guest_dir.mkdir()
    monkeypatch.setattr(bhyve, "find_available_vnc_port", lambda start=5900, limit=200: 5900)
    config = {"loader": "uefi", "cpu": "1", "memory": "512M", "graphics": "yes"}

    plan = bhyve.build_plan("g1", guest_dir, tmp_path, config, wait_for_vnc=True)

    assert plan.fbuf_device == "-s 4:0,fbuf,tcp=0.0.0.0:5900,wait"


def test_wait_for_vnc_false_by_default(tmp_path, firmware_dir, monkeypatch):
    guest_dir = tmp_path / "g1"
    guest_dir.mkdir()
    monkeypatch.setattr(bhyve, "find_available_vnc_port", lambda start=5900, limit=200: 5900)
    config = {"loader": "uefi", "cpu": "1", "memory": "512M", "graphics": "yes"}

    plan = bhyve.build_plan("g1", guest_dir, tmp_path, config)

    assert plan.fbuf_device == "-s 4:0,fbuf,tcp=0.0.0.0:5900"


def test_wait_for_vnc_ignored_without_graphics(tmp_path, firmware_dir, monkeypatch):
    guest_dir = tmp_path / "g1"
    guest_dir.mkdir()
    config = {"loader": "uefi", "cpu": "1", "memory": "512M"}

    plan = bhyve.build_plan("g1", guest_dir, tmp_path, config, wait_for_vnc=True)

    assert plan.fbuf_device is None


def test_generates_uuid_and_mac_when_missing(tmp_path, firmware_dir):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    config = {
        "loader": "uefi",
        "cpu": "2",
        "memory": "1G",
        "network0_type": "virtio-net",
        "network0_switch": "public",
    }

    plan = bhyve.build_plan("web1", guest_dir, tmp_path, config)

    assert plan.uuid_generated
    assert plan.mac_updates == {"network0_mac": plan.networks[0].mac}
    assert plan.networks[0].mac.startswith("58:9c:fc:0")


def test_rejects_unsupported_disk_dev(tmp_path, firmware_dir):
    guest_dir = tmp_path / "web1"
    guest_dir.mkdir()
    config = {
        "loader": "uefi",
        "cpu": "1",
        "memory": "512M",
        "disk0_type": "virtio-blk",
        "disk0_name": "zdisk",
        "disk0_dev": "zvol",
    }
    with pytest.raises(bhyve.LaunchPlanError, match="zvol"):
        bhyve.build_plan("web1", guest_dir, tmp_path, config)
