from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import make_token

client = TestClient(app)


def test_rejects_missing_token():
    resp = client.get("/api/vms")
    assert resp.status_code == 401


def test_rejects_token_with_wrong_audience():
    token = make_token(["vm-viewer"], audience="some-other-client")
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_rejects_token_with_wrong_issuer():
    token = make_token(["vm-viewer"], issuer="https://not-our-keycloak/realms/evil")
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_viewer_role_cannot_start_vm():
    token = make_token(["vm-viewer"])
    resp = client.post("/api/vms/anything/start", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_no_roles_cannot_read_vms():
    token = make_token([])
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


def test_operator_role_can_read_vms():
    token = make_token(["vm-operator"])
    resp = client.get("/api/vms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
