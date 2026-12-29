from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import auth, auth_local
from app.api import auth as auth_api
from app.main import app
from app.schemas import LoginRequest

client = TestClient(app)


@pytest.fixture
def local_settings():
    # The module-level test config (tests/conftest.py) is keycloak-backed —
    # these tests build a "local"-flavored Settings by hand rather than
    # reloading the whole app under a different config.
    return dataclasses.replace(
        auth._settings,
        auth_backend="local",
        local_auth_secret="test-local-secret-at-least-32-bytes-long",
        local_auth_group="bhyad",
        local_auth_pam_service="login",
    )


def test_login_404s_under_keycloak_backend():
    # The global test app is wired for the keycloak backend (conftest's
    # BHYAD_CONFIG) — this route is local-backend-only.
    resp = client.post("/api/auth/login", json={"username": "alice", "password": "x"})
    assert resp.status_code == 404


def test_refresh_requires_a_token_even_under_keycloak_backend():
    # get_current_user runs (and rejects a missing token) before the
    # route's own "backend must be local" guard is even reached.
    resp = client.post("/api/auth/refresh")
    assert resp.status_code == 401


class TestAuthLocalModule:
    def test_is_in_access_group_via_supplementary_membership(self, local_settings, monkeypatch):
        monkeypatch.setattr(auth_local.pwd, "getpwnam", lambda u: SimpleNamespace(pw_gid=100))
        monkeypatch.setattr(auth_local.grp, "getgrnam", lambda g: SimpleNamespace(gr_gid=200))
        monkeypatch.setattr(auth_local.os, "getgrouplist", lambda u, gid: [gid, 200])
        assert auth_local.is_in_access_group("alice", local_settings) is True

    def test_is_in_access_group_via_primary_group(self, local_settings, monkeypatch):
        # Primary-group membership doesn't show up in grp.getgrnam(...).gr_mem
        # (supplementary members only) — os.getgrouplist is what catches this.
        monkeypatch.setattr(auth_local.pwd, "getpwnam", lambda u: SimpleNamespace(pw_gid=200))
        monkeypatch.setattr(auth_local.grp, "getgrnam", lambda g: SimpleNamespace(gr_gid=200))
        monkeypatch.setattr(auth_local.os, "getgrouplist", lambda u, gid: [gid])
        assert auth_local.is_in_access_group("alice", local_settings) is True

    def test_is_in_access_group_false_when_not_a_member(self, local_settings, monkeypatch):
        monkeypatch.setattr(auth_local.pwd, "getpwnam", lambda u: SimpleNamespace(pw_gid=100))
        monkeypatch.setattr(auth_local.grp, "getgrnam", lambda g: SimpleNamespace(gr_gid=200))
        monkeypatch.setattr(auth_local.os, "getgrouplist", lambda u, gid: [gid])
        assert auth_local.is_in_access_group("alice", local_settings) is False

    def test_is_in_access_group_false_for_unknown_user_or_group(self, local_settings, monkeypatch):
        def _raise(*_a, **_kw):
            raise KeyError("no such user")

        monkeypatch.setattr(auth_local.pwd, "getpwnam", _raise)
        assert auth_local.is_in_access_group("ghost", local_settings) is False

    def test_pam_authenticate_delegates_to_pam_module(self, local_settings, monkeypatch):
        calls = []

        class _FakePam:
            def authenticate(self, username, password, service):
                calls.append((username, password, service))
                return True

        monkeypatch.setattr(auth_local.pam, "pam", lambda: _FakePam())
        assert auth_local.pam_authenticate("alice", "s3cret", local_settings) is True
        assert calls == [("alice", "s3cret", "login")]

    def test_issue_and_decode_token_round_trip(self, local_settings):
        token = auth_local.issue_token("alice", local_settings)
        claims = auth_local.decode_token(token, local_settings)
        assert claims["sub"] == "alice"
        assert claims["roles"] == [local_settings.role_operator]

    def test_decode_token_rejects_wrong_secret(self, local_settings):
        token = auth_local.issue_token("alice", local_settings)
        wrong_settings = dataclasses.replace(local_settings, local_auth_secret="wrong-secret-also-32-bytes-long!")
        with pytest.raises(jwt.PyJWTError):
            auth_local.decode_token(token, wrong_settings)

    def test_refresh_token_reissues_for_same_subject(self, local_settings):
        fresh = auth_local.refresh_token("alice", local_settings)
        claims = auth_local.decode_token(fresh, local_settings)
        assert claims["sub"] == "alice"


class TestGetCurrentUserLocal:
    def test_valid_token_resolves_user(self, local_settings, monkeypatch):
        monkeypatch.setattr(auth, "_settings", local_settings)
        token = auth_local.issue_token("alice", local_settings)
        user = auth._get_current_user_local(token)
        assert user.subject == "alice"
        assert user.username == "alice"
        assert local_settings.role_operator in user.roles

    def test_invalid_token_raises_401(self, local_settings, monkeypatch):
        monkeypatch.setattr(auth, "_settings", local_settings)
        with pytest.raises(HTTPException) as exc_info:
            auth._get_current_user_local("not-a-real-token")
        assert exc_info.value.status_code == 401


class TestAuthApiRoutes:
    def test_login_rejects_wrong_password(self, local_settings, monkeypatch):
        monkeypatch.setattr(auth_api, "get_settings", lambda: local_settings)
        monkeypatch.setattr(auth_local, "pam_authenticate", lambda u, p, s: False)
        with pytest.raises(HTTPException) as exc_info:
            auth_api.login(LoginRequest(username="alice", password="wrong"))
        assert exc_info.value.status_code == 401

    def test_login_rejects_user_not_in_group(self, local_settings, monkeypatch):
        monkeypatch.setattr(auth_api, "get_settings", lambda: local_settings)
        monkeypatch.setattr(auth_local, "pam_authenticate", lambda u, p, s: True)
        monkeypatch.setattr(auth_local, "is_in_access_group", lambda u, s: False)
        with pytest.raises(HTTPException) as exc_info:
            auth_api.login(LoginRequest(username="alice", password="right"))
        assert exc_info.value.status_code == 403

    def test_login_succeeds_and_issues_token(self, local_settings, monkeypatch):
        monkeypatch.setattr(auth_api, "get_settings", lambda: local_settings)
        monkeypatch.setattr(auth_local, "pam_authenticate", lambda u, p, s: True)
        monkeypatch.setattr(auth_local, "is_in_access_group", lambda u, s: True)
        result = auth_api.login(LoginRequest(username="alice", password="right"))
        claims = auth_local.decode_token(result.access_token, local_settings)
        assert claims["sub"] == "alice"
        assert result.token_type == "bearer"

    def test_refresh_reissues_for_authenticated_subject(self, local_settings, monkeypatch):
        monkeypatch.setattr(auth_api, "get_settings", lambda: local_settings)
        fake_user = auth.User(subject="alice", username="alice", roles=frozenset({local_settings.role_operator}))
        result = auth_api.refresh(user=fake_user)
        claims = auth_local.decode_token(result.access_token, local_settings)
        assert claims["sub"] == "alice"
