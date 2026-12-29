from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import get_session_factory
from app.main import app
from app.storage import backup as backup_storage
from app.storage import guests as guests_storage
from app.storage import isos as isos_storage
from app.storage import settings as settings_storage
from tests.conftest import insert_guest, make_token

client = TestClient(app)


@pytest.fixture
def session():
    factory = get_session_factory()
    s = factory()
    try:
        yield s
    finally:
        s.close()


def test_export_yaml_round_trips_through_restore(session, tmp_path):
    iso_dir = tmp_path / "isos"
    iso_dir.mkdir()

    insert_guest(session, "web1", datastore_path=tmp_path)
    insert_guest(session, "web2", datastore_path=tmp_path)
    settings_storage.add_vm_dir(session, str(tmp_path))
    guests_storage.set_autostart(session, "web1", True)
    guests_storage.set_autostart(session, "web2", True)
    isos_storage.add_iso_directory(session, str(iso_dir))

    text = backup_storage.export_yaml(session)
    assert "bhyad config backup" in text  # the comment header survives

    # Wipe everything but the guests themselves, then restore from the
    # exported text.
    settings_storage.set_setting(session, settings_storage.VM_DIR_KEY, "")
    guests_storage.set_autostart(session, "web1", False)
    guests_storage.set_autostart(session, "web2", False)
    isos_storage.remove_iso_directory(session, str(iso_dir))

    result = backup_storage.restore_yaml(session, text)

    assert result.vm_dirs == [str(tmp_path)]
    assert result.autostart == ["web1", "web2"]
    assert result.iso_directories == [str(iso_dir)]
    assert result.warnings == []


def test_restore_rejects_malformed_yaml(session):
    with pytest.raises(backup_storage.BackupError, match="invalid YAML"):
        backup_storage.restore_yaml(session, "not: valid: yaml: [")


def test_restore_rejects_non_mapping(session):
    with pytest.raises(backup_storage.BackupError, match="mapping"):
        backup_storage.restore_yaml(session, "- just\n- a\n- list\n")


def test_restore_skips_missing_directories_with_warning(session):
    # A plain vm_dir path always "resolves" (bhyad doesn't require the
    # datastore to pre-exist — see resolve_datastore_path) — only a
    # zfs: spec with no matching dataset actually fails to resolve.
    # "web1" has no matching guest row either — warned and skipped, same
    # as the other two.
    text = """
    vm_dirs: [zfs:nonexistent-pool/does-not-exist]
    autostart: [web1]
    iso_directories: [/nonexistent/isos]
    """
    result = backup_storage.restore_yaml(session, text)

    assert result.vm_dirs == []  # not applied — warned instead
    assert result.autostart == []  # no such VM — warned instead
    assert result.iso_directories == []
    assert len(result.warnings) == 3


def test_restore_replaces_rather_than_merges(session, tmp_path):
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    new_dir = tmp_path / "new"
    new_dir.mkdir()
    isos_storage.add_iso_directory(session, str(old_dir))

    backup_storage.restore_yaml(session, f"iso_directories: [{new_dir}]\n")

    assert isos_storage.list_iso_directories(session) == [str(new_dir)]


def test_api_backup_requires_auth():
    resp = client.get("/api/settings/backup")
    assert resp.status_code == 401


def test_api_backup_returns_yaml():
    token = make_token(["vm-operator"])
    resp = client.get("/api/settings/backup", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/yaml")
    assert "attachment" in resp.headers["content-disposition"]
    assert "bhyad_backup_version" in resp.text


def test_api_restore_requires_operator():
    token = make_token(["vm-viewer"])
    resp = client.post(
        "/api/settings/restore", json={"yaml": "autostart: []\n"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403


def test_api_restore_maps_bad_yaml_to_422():
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/settings/restore",
        json={"yaml": "- not\n- a\n- mapping\n"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 422


def test_api_restore_happy_path(session, tmp_path):
    insert_guest(session, "web1", datastore_path=tmp_path)

    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/settings/restore",
        json={"yaml": f"vm_dirs: [{tmp_path}]\nautostart: [web1]\n"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["vm_dirs"] == [str(tmp_path)]
    assert body["autostart"] == ["web1"]
    assert body["warnings"] == []


def test_restore_accepts_legacy_singular_vm_dir_key(session, tmp_path):
    """Backward compat for backups taken before multi-datastore support."""
    result = backup_storage.restore_yaml(session, f"vm_dir: {tmp_path}\n")

    assert result.vm_dirs == [str(tmp_path)]
