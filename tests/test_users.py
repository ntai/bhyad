from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import auth, keycloak_admin
from app.api import users as users_api
from app.main import app
from tests.conftest import make_token

client = TestClient(app)


def _headers(roles):
    token = make_token(list(roles))
    return {"Authorization": f"Bearer {token}"}


def test_api_requires_operator():
    resp = client.get("/api/users", headers=_headers(["vm-viewer"]))
    assert resp.status_code == 403


def test_api_returns_503_when_admin_not_configured():
    # The default test settings (tests/conftest.py) have no
    # keycloak_admin: section, matching a fresh bhyad.yaml.
    resp = client.get("/api/users", headers=_headers(["vm-operator"]))
    assert resp.status_code == 503


def _configured_settings():
    return dataclasses.replace(
        auth._settings,
        keycloak_admin_username="bhyad-admin",
        keycloak_admin_password="secret",
    )


def test_api_list_create_update_delete(monkeypatch):
    fake_settings = _configured_settings()
    monkeypatch.setattr(users_api, "get_settings", lambda: fake_settings)

    records = [
        keycloak_admin.UserRecord(
            id="u1", username="alice", email="alice@example.com", enabled=True, role="viewer"
        )
    ]
    monkeypatch.setattr(keycloak_admin, "list_users", lambda settings: records)

    resp = client.get("/api/users", headers=_headers(["vm-operator"]))
    assert resp.status_code == 200
    assert resp.json() == [
        {"id": "u1", "username": "alice", "email": "alice@example.com", "enabled": True, "role": "viewer"}
    ]

    created = keycloak_admin.UserRecord(
        id="u2", username="bob", email="bob@example.com", enabled=True, role="operator"
    )
    create_calls = []
    monkeypatch.setattr(
        keycloak_admin,
        "create_user",
        lambda settings, **kwargs: create_calls.append(kwargs) or created,
    )
    resp = client.post(
        "/api/users",
        json={"username": "bob", "email": "bob@example.com", "role": "operator"},
        headers=_headers(["vm-operator"]),
    )
    assert resp.status_code == 201
    assert resp.json()["username"] == "bob"
    assert create_calls == [{"username": "bob", "email": "bob@example.com", "role": "operator"}]

    set_role_calls = []
    monkeypatch.setattr(
        keycloak_admin,
        "set_role",
        lambda settings, user_id, role: set_role_calls.append((user_id, role)),
    )
    monkeypatch.setattr(keycloak_admin, "list_users", lambda settings: [created])
    resp = client.patch(
        "/api/users/u2", json={"role": "operator"}, headers=_headers(["vm-operator"])
    )
    assert resp.status_code == 200
    assert set_role_calls == [("u2", "operator")]

    reset_calls = []
    monkeypatch.setattr(
        keycloak_admin, "send_reset_email", lambda settings, user_id: reset_calls.append(user_id)
    )
    resp = client.post("/api/users/u2/reset-password", headers=_headers(["vm-operator"]))
    assert resp.status_code == 202
    assert reset_calls == ["u2"]

    delete_calls = []
    monkeypatch.setattr(
        keycloak_admin, "delete_user", lambda settings, user_id: delete_calls.append(user_id)
    )
    resp = client.delete("/api/users/u2", headers=_headers(["vm-operator"]))
    assert resp.status_code == 204
    assert delete_calls == ["u2"]


def test_api_maps_keycloak_admin_error_to_409(monkeypatch):
    fake_settings = _configured_settings()
    monkeypatch.setattr(users_api, "get_settings", lambda: fake_settings)

    def boom(settings, **kwargs):
        raise keycloak_admin.KeycloakAdminError("user 'bob' already exists")

    monkeypatch.setattr(keycloak_admin, "create_user", boom)

    resp = client.post(
        "/api/users",
        json={"username": "bob", "email": "bob@example.com", "role": "viewer"},
        headers=_headers(["vm-operator"]),
    )
    assert resp.status_code == 409
