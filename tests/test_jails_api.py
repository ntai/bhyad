from __future__ import annotations

import dataclasses
import subprocess
import tarfile

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import auth
from app.api import jails as jails_module
from app.db import get_session_factory
from app.main import app
from app.storage import jail_releases
from app.vmbhyve import jail as vmjail
from app.vmbhyve import netconf

from .conftest import make_token

client = TestClient(app)

SHELL = "/api/jails/web1/console/shell"


@pytest.fixture
def jail_settings(tmp_path, monkeypatch):
    fake_settings = dataclasses.replace(auth._settings, datastore_paths=[tmp_path])
    monkeypatch.setattr(jails_module, "get_settings", lambda: fake_settings)
    return fake_settings


@pytest.fixture
def real_release_tarball(tmp_path):
    root = tmp_path / "fake-release"
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "rc.conf").write_text("")
    tarball = tmp_path / "release.txz"
    with tarfile.open(tarball, "w:xz") as tar:
        for entry in ["etc", "etc/rc.conf"]:
            tar.add(root / entry, arcname=entry)
    return tarball


def _operator():
    return {"authorization": f"Bearer {make_token(['vm-operator'])}"}


def _viewer():
    # There's no separate viewer tier any more (require_viewer is an
    # alias for require_operator) -- "vm-viewer" is deliberately a role
    # that does NOT satisfy require_operator, same convention
    # test_presets_api.py uses for its "requires operator" 403 checks.
    return {"authorization": f"Bearer {make_token(['vm-operator'])}"}


def _non_operator():
    return {"authorization": f"Bearer {make_token(['vm-viewer'])}"}


def _cache_release(jail_settings, real_release_tarball):
    dest = jail_releases.tarball_path(jail_settings, "14.5-RELEASE")
    dest.parent.mkdir(parents=True)
    dest.write_bytes(real_release_tarball.read_bytes())


def test_api_list_jails_empty(jail_settings):
    resp = client.get("/api/jails", headers=_viewer())
    assert resp.status_code == 200
    assert resp.json() == []


def test_api_create_jail_success(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    resp = client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "web1"
    assert body["release"] == "14.5-RELEASE"
    assert body["status"] == "stopped"

    resp = client.get("/api/jails/web1", headers=_viewer())
    assert resp.status_code == 200
    assert resp.json()["name"] == "web1"


def test_api_create_jail_rejects_when_release_not_downloaded(jail_settings):
    resp = client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )
    assert resp.status_code == 409


def test_api_create_jail_rejects_invalid_name(jail_settings, real_release_tarball):
    _cache_release(jail_settings, real_release_tarball)
    resp = client.post(
        "/api/jails",
        json={"name": "../etc", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )
    assert resp.status_code == 422


def test_api_create_jail_requires_operator(jail_settings, real_release_tarball):
    _cache_release(jail_settings, real_release_tarball)
    resp = client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_non_operator(),
    )
    assert resp.status_code == 403


def test_api_create_dhcp_jail(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    resp = client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "use_dhcp": True, "switch": "public"},
        headers=_operator(),
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["use_dhcp"] is True
    assert body["ip4_addr"] is None


def test_api_create_jail_rejects_ip_and_dhcp_together(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")

    resp = client.post(
        "/api/jails",
        json={
            "name": "web1",
            "release": "14.5-RELEASE",
            "ip4_addr": "192.168.10.50/24",
            "use_dhcp": True,
            "switch": "public",
        },
        headers=_operator(),
    )

    assert resp.status_code == 409


def test_api_update_jail_switches_to_dhcp(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )

    resp = client.patch("/api/jails/web1", json={"use_dhcp": True}, headers=_operator())

    assert resp.status_code == 200
    body = resp.json()
    assert body["use_dhcp"] is True
    assert body["ip4_addr"] is None


def test_api_update_jail_changes_ip(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )

    resp = client.patch("/api/jails/web1", json={"ip4_addr": "192.168.10.60/24"}, headers=_operator())

    assert resp.status_code == 200
    assert resp.json()["ip4_addr"] == "192.168.10.60/24"


def test_api_update_jail_unknown_404(jail_settings):
    resp = client.patch("/api/jails/does-not-exist", json={"ip4_addr": "192.168.10.60/24"}, headers=_operator())
    assert resp.status_code == 404


def test_api_update_jail_requires_operator(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )

    resp = client.patch("/api/jails/web1", json={"use_dhcp": True}, headers=_non_operator())

    assert resp.status_code == 403


def test_api_get_unknown_jail_404(jail_settings):
    resp = client.get("/api/jails/does-not-exist", headers=_viewer())
    assert resp.status_code == 404


def test_api_destroy_unknown_jail_404(jail_settings):
    resp = client.delete("/api/jails/does-not-exist", headers=_operator())
    assert resp.status_code == 404


def test_api_destroy_jail_success(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: False)

    resp = client.delete("/api/jails/web1", headers=_operator())
    assert resp.status_code == 204

    resp = client.get("/api/jails/web1", headers=_viewer())
    assert resp.status_code == 404


def test_api_start_jail_success(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )

    run_calls = []

    def fake_run(argv, **kwargs):
        run_calls.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    # Simulate "now running" after the fake jail -c call succeeds.
    state = {"running": False}
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: state["running"])
    monkeypatch.setattr(netconf, "add_bridge_alias", lambda switch, cidr: None)

    def fake_run_and_flip(argv, **kwargs):
        run_calls.append(argv)
        state["running"] = True
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(vmjail.subprocess, "run", fake_run_and_flip)

    resp = client.post("/api/jails/web1/start", headers=_operator())
    assert resp.status_code == 202
    assert resp.json()["status"] == "running"
    assert run_calls and run_calls[0][:2] == ["jail", "-c"]


def test_api_start_jail_conflict_when_already_running(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: True)

    resp = client.post("/api/jails/web1/start", headers=_operator())
    assert resp.status_code == 409


def test_api_stop_jail_success(jail_settings, real_release_tarball, monkeypatch):
    _cache_release(jail_settings, real_release_tarball)
    monkeypatch.setattr(netconf, "switch_interface", lambda name: "bridge0")
    client.post(
        "/api/jails",
        json={"name": "web1", "release": "14.5-RELEASE", "ip4_addr": "192.168.10.50/24", "switch": "public"},
        headers=_operator(),
    )

    state = {"running": True}
    monkeypatch.setattr(vmjail, "_is_jail_running", lambda name: state["running"])
    monkeypatch.setattr(netconf, "remove_bridge_alias", lambda switch, cidr: None)

    def fake_run(argv, **kwargs):
        # Only the actual `jail -r` call flips "running" -- load_jail's
        # own live_ip4_addr lookup (via jexec) also goes through this
        # same patched subprocess.run and must not trip the state over
        # on its own.
        if argv[:2] == ["jail", "-r"]:
            state["running"] = False
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(vmjail.subprocess, "run", fake_run)

    resp = client.post("/api/jails/web1/stop", headers=_operator())
    assert resp.status_code == 202
    assert resp.json()["status"] == "stopped"


def test_api_start_stop_require_operator(jail_settings):
    resp = client.post("/api/jails/web1/start", headers=_non_operator())
    assert resp.status_code == 403
    resp = client.post("/api/jails/web1/stop", headers=_non_operator())
    assert resp.status_code == 403


def test_api_list_releases_reports_cached_state(jail_settings, real_release_tarball):
    resp = client.get("/api/jail-releases", headers=_viewer())
    assert resp.status_code == 200
    entries = {e["release"]: e for e in resp.json()}
    assert entries["14.5-RELEASE"]["cached"] is False

    _cache_release(jail_settings, real_release_tarball)

    resp = client.get("/api/jail-releases", headers=_viewer())
    entries = {e["release"]: e for e in resp.json()}
    assert entries["14.5-RELEASE"]["cached"] is True


def test_api_download_release_job_lifecycle(jail_settings, monkeypatch):
    monkeypatch.setattr(jail_releases, "run_download_job", lambda *a, **k: None)

    resp = client.post("/api/jail-releases/14.5-RELEASE/download", headers=_operator())
    assert resp.status_code == 202
    job_id = resp.json()["id"]

    resp = client.get("/api/jail-releases/download-jobs", headers=_viewer())
    assert resp.status_code == 200
    assert any(j["id"] == job_id for j in resp.json())

    resp = client.get(f"/api/jail-releases/download-jobs/{job_id}", headers=_viewer())
    assert resp.status_code == 200
    assert resp.json()["id"] == job_id

    resp = client.get("/api/jail-releases/download-jobs/nonexistent", headers=_viewer())
    assert resp.status_code == 404


def test_api_download_release_rejects_already_cached(jail_settings, real_release_tarball):
    _cache_release(jail_settings, real_release_tarball)
    resp = client.post("/api/jail-releases/14.5-RELEASE/download", headers=_operator())
    assert resp.status_code == 409


def test_api_purge_release_removes_cache(jail_settings, real_release_tarball):
    _cache_release(jail_settings, real_release_tarball)
    resp = client.delete("/api/jail-releases/14.5-RELEASE/cache", headers=_operator())
    assert resp.status_code == 200
    assert resp.json()["cached"] is False


def _close_code(url, **kwargs) -> int:
    with pytest.raises(WebSocketDisconnect) as info:
        with client.websocket_connect(url, **kwargs) as ws:
            ws.receive_bytes()
    return info.value.code


def test_shell_console_rejects_anonymous(jail_settings, monkeypatch):
    monkeypatch.setattr(vmjail, "load_jail", lambda session, name: None)
    assert _close_code(SHELL) == 1008


def test_shell_console_not_found(jail_settings, monkeypatch):
    monkeypatch.setattr(vmjail, "load_jail", lambda session, name: None)
    assert _close_code(SHELL, headers=_operator()) == 4404


def test_shell_console_unavailable_when_not_running(jail_settings, monkeypatch):
    info = vmjail.JailInfo(
        name="web1",
        status=vmjail.GuestStatus.STOPPED,
        release="14.5-RELEASE",
        ip4_addr="192.168.10.50/24",
        use_dhcp=False,
        switch="public",
        autostart=False,
        live_ip4_addr=None,
    )
    monkeypatch.setattr(vmjail, "load_jail", lambda session, name: info)
    assert _close_code(SHELL, headers=_operator()) == 4409
