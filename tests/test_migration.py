from __future__ import annotations

import pytest

from app.models import GuestRecord
from app.storage import guests as storage_guests
from app.storage import settings as settings_storage
from app.vmbhyve import migration
from app.vmbhyve.guest import to_config_dict
from app.vmbhyve.parser import parse_conf


def _write_conf(datastore_path, name, text):
    guest_dir = datastore_path / name
    guest_dir.mkdir()
    (guest_dir / f"{name}.conf").write_text(text)
    return guest_dir


def test_import_guest_conf_basic(tmp_path, db_session):
    _write_conf(
        tmp_path,
        "web1",
        'loader="uefi"\ncpu="2"\nmemory="1G"\nuefi_vars="yes"\n'
        'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
        'network0_type="virtio-net"\nnetwork0_switch="public"\nnetwork0_mac="58:9c:fc:00:00:01"\n',
    )

    result = migration.import_guest_conf(db_session, tmp_path, "web1")

    assert result == migration.ImportResult(
        name="web1", disks_imported=1, networks_imported=1, unknown_keys=[]
    )
    row = db_session.get(GuestRecord, "web1")
    assert row is not None
    assert row.cpu == "2"
    assert row.memory == "1G"
    assert row.loader == "uefi"
    assert row.uefi_vars is True
    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].type == "virtio-blk"
    assert disks[0].name == "disk0.img"
    networks = storage_guests.list_networks(db_session, "web1")
    assert networks[0].switch == "public"
    assert networks[0].mac == "58:9c:fc:00:00:01"


def test_import_guest_conf_multi_disk_with_bootindex_opts(tmp_path, db_session):
    _write_conf(
        tmp_path,
        "web1",
        'cpu="2"\nmemory="1G"\n'
        'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\ndisk0_opts="bootindex=1"\n'
        'disk1_type="ahci-cd"\ndisk1_dev="custom"\ndisk1_name="/isos/netboot.iso"\ndisk1_opts="bootindex=0"\n',
    )

    migration.import_guest_conf(db_session, tmp_path, "web1")

    disks = storage_guests.list_disks(db_session, "web1")
    assert disks[0].opts == "bootindex=1"
    assert disks[1].type == "ahci-cd"
    assert disks[1].dev == "custom"
    assert disks[1].name == "/isos/netboot.iso"
    assert disks[1].opts == "bootindex=0"


def test_import_guest_conf_unknown_key_kept_in_extra_conf(tmp_path, db_session):
    _write_conf(
        tmp_path,
        "web1",
        'cpu="2"\nmemory="1G"\nvnc_password="hunter2"\ncpu_sockets="2"\n',
    )

    result = migration.import_guest_conf(db_session, tmp_path, "web1")

    assert sorted(result.unknown_keys) == ["cpu_sockets", "vnc_password"]
    row = db_session.get(GuestRecord, "web1")
    assert row.extra_conf == {"vnc_password": "hunter2", "cpu_sockets": "2"}


def test_import_guest_conf_carries_over_legacy_autostart_setting(tmp_path, db_session):
    # autostart was never a .conf field — it lived only in the old
    # vm_list Setting (one shared space-separated string, superseded by
    # guests.autostart). Importing must carry it over per-name, or a
    # guest that had it on would silently lose it.
    settings_storage.set_setting(db_session, settings_storage.VM_LIST_KEY, "web1 web2")
    _write_conf(tmp_path, "web1", 'cpu="2"\nmemory="1G"\n')
    _write_conf(tmp_path, "web3", 'cpu="2"\nmemory="1G"\n')

    migration.import_guest_conf(db_session, tmp_path, "web1")
    migration.import_guest_conf(db_session, tmp_path, "web3")

    assert db_session.get(GuestRecord, "web1").autostart is True
    assert db_session.get(GuestRecord, "web3").autostart is False  # not in the legacy list


def test_import_guest_conf_rejects_missing_cpu_or_memory(tmp_path, db_session):
    _write_conf(tmp_path, "web1", 'cpu="2"\n')

    with pytest.raises(migration.MigrationError, match="missing cpu and/or memory"):
        migration.import_guest_conf(db_session, tmp_path, "web1")
    assert db_session.get(GuestRecord, "web1") is None


def test_import_guest_conf_rejects_missing_file(tmp_path, db_session):
    with pytest.raises(migration.MigrationError, match="does not exist"):
        migration.import_guest_conf(db_session, tmp_path, "ghost")


def test_import_guest_conf_rejects_if_already_imported(tmp_path, db_session):
    _write_conf(tmp_path, "web1", 'cpu="2"\nmemory="1G"\n')
    migration.import_guest_conf(db_session, tmp_path, "web1")

    with pytest.raises(migration.MigrationError, match="already has a database row"):
        migration.import_guest_conf(db_session, tmp_path, "web1")


def test_export_guest_conf_round_trip(tmp_path, db_session):
    _write_conf(
        tmp_path,
        "web1",
        'cpu="2"\nmemory="1G"\nuefi_vars="yes"\nvnc_password="hunter2"\n'
        'disk0_type="virtio-blk"\ndisk0_name="disk0.img"\n'
        'network0_type="virtio-net"\nnetwork0_switch="public"\n',
    )
    migration.import_guest_conf(db_session, tmp_path, "web1")

    conf_path = migration.export_guest_conf(db_session, "web1")

    reparsed = parse_conf(conf_path)
    row = db_session.get(GuestRecord, "web1")
    disks = storage_guests.list_disks(db_session, "web1")
    networks = storage_guests.list_networks(db_session, "web1")
    assert reparsed == to_config_dict(row, disks, networks)
    assert reparsed["vnc_password"] == "hunter2"
    assert reparsed["disk0_name"] == "disk0.img"
    assert reparsed["network0_switch"] == "public"


def test_export_guest_conf_missing_guest_raises(db_session):
    with pytest.raises(migration.MigrationError, match="not found"):
        migration.export_guest_conf(db_session, "ghost")


def test_sweep_import_untracked_guests_imports_new_and_skips_existing(tmp_path, db_session):
    _write_conf(tmp_path, "web1", 'cpu="2"\nmemory="1G"\n')
    _write_conf(tmp_path, "web2", 'cpu="4"\nmemory="2G"\n')
    migration.import_guest_conf(db_session, tmp_path, "web1")  # already imported

    results = migration.sweep_import_untracked_guests(db_session, [tmp_path])

    assert [r.name for r in results] == ["web2"]
    assert db_session.get(GuestRecord, "web1").cpu == "2"
    assert db_session.get(GuestRecord, "web2").cpu == "4"


def test_sweep_import_untracked_guests_is_idempotent(tmp_path, db_session):
    _write_conf(tmp_path, "web1", 'cpu="2"\nmemory="1G"\n')

    first = migration.sweep_import_untracked_guests(db_session, [tmp_path])
    second = migration.sweep_import_untracked_guests(db_session, [tmp_path])

    assert [r.name for r in first] == ["web1"]
    assert second == []


def test_sweep_import_untracked_guests_isolates_one_failure(tmp_path, db_session):
    _write_conf(tmp_path, "broken", 'cpu="2"\n')  # missing memory
    _write_conf(tmp_path, "web2", 'cpu="4"\nmemory="2G"\n')

    results = migration.sweep_import_untracked_guests(db_session, [tmp_path])

    assert [r.name for r in results] == ["web2"]
    assert db_session.get(GuestRecord, "broken") is None
    assert db_session.get(GuestRecord, "web2") is not None


def test_sweep_import_untracked_guests_skips_non_guest_directories(tmp_path, db_session):
    (tmp_path / ".config").mkdir()  # switches' system.conf lives here, not a guest
    _write_conf(tmp_path, "web1", 'cpu="2"\nmemory="1G"\n')

    results = migration.sweep_import_untracked_guests(db_session, [tmp_path])

    assert [r.name for r in results] == ["web1"]
