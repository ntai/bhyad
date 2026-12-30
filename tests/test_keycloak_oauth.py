from __future__ import annotations

import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import auth, keycloak_oauth
from app.api import auth as auth_api
from app.config import get_settings
from app.main import app

client = TestClient(app)

# The global test app is keycloak-backed (tests/conftest.py's
# BHYAD_CONFIG) — all of this is exercised against that, no monkeypatched
# settings needed, unlike tests/test_auth_local.py's local-backend tests.
_settings = get_settings()


class _FakeTokenResponse:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


def _stash_cookie(state: str, code_verifier: str, next_path: str = "/") -> str:
    return base64.urlsafe_b64encode(
        json.dumps({"state": state, "code_verifier": code_verifier, "next": next_path}).encode()
    ).decode()


def test_login_404s_under_local_backend(monkeypatch):
    import dataclasses

    from fastapi import HTTPException

    local_settings = dataclasses.replace(_settings, auth_backend="local", local_auth_secret="x" * 32)
    monkeypatch.setattr(keycloak_oauth, "get_settings", lambda: local_settings)
    with pytest.raises(HTTPException) as exc_info:
        keycloak_oauth.keycloak_login(request=None, next="/")
    assert exc_info.value.status_code == 404


def test_login_redirects_to_keycloak_authorize_with_pkce():
    resp = client.get("/api/auth/keycloak/login", follow_redirects=False)
    assert resp.status_code in (302, 307)
    location = resp.headers["location"]
    assert location.startswith(f"{_settings.keycloak_issuer}/protocol/openid-connect/auth?")
    assert "code_challenge=" in location
    assert "code_challenge_method=S256" in location
    assert "client_id=bhyad-frontend" in location
    assert "redirect_uri=" in location
    set_cookie_headers = resp.headers.get_list("set-cookie")
    assert any(h.startswith(f"{keycloak_oauth.OAUTH_STATE_COOKIE}=") and "HttpOnly" in h for h in set_cookie_headers)


def test_login_rejects_open_redirect_next(monkeypatch):
    resp = client.get(
        "/api/auth/keycloak/login", params={"next": "https://evil.example/phish"}, follow_redirects=False
    )
    assert resp.status_code in (302, 307)
    cookie_value = resp.cookies.get(keycloak_oauth.OAUTH_STATE_COOKIE)
    stashed = json.loads(base64.urlsafe_b64decode(cookie_value))
    assert stashed["next"] == "/"


def test_callback_rejects_missing_code_or_state():
    resp = client.get("/api/auth/keycloak/callback")
    assert resp.status_code == 400


def test_callback_rejects_state_mismatch():
    cookie = _stash_cookie(state="real-state", code_verifier="verifier123")
    resp = client.get(
        "/api/auth/keycloak/callback",
        params={"code": "abc", "state": "wrong-state"},
        cookies={keycloak_oauth.OAUTH_STATE_COOKIE: cookie},
    )
    assert resp.status_code == 400


def test_callback_exchanges_code_and_sets_cookies(monkeypatch):
    calls = []

    def fake_post(url, data=None, timeout=None):
        calls.append((url, data))
        return _FakeTokenResponse(
            200, {"access_token": "new-access", "refresh_token": "new-refresh", "id_token": "new-id"}
        )

    monkeypatch.setattr(httpx, "post", fake_post)

    cookie = _stash_cookie(state="real-state", code_verifier="verifier123", next_path="/vms")
    resp = client.get(
        "/api/auth/keycloak/callback",
        params={"code": "auth-code-xyz", "state": "real-state"},
        cookies={keycloak_oauth.OAUTH_STATE_COOKIE: cookie},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == "/vms"

    assert len(calls) == 1
    url, data = calls[0]
    assert url == f"{_settings.keycloak_issuer}/protocol/openid-connect/token"
    assert data["grant_type"] == "authorization_code"
    assert data["code"] == "auth-code-xyz"
    assert data["code_verifier"] == "verifier123"

    set_cookie_headers = resp.headers.get_list("set-cookie")
    assert any(
        h.startswith(f"{auth.SESSION_COOKIE}=new-access") and "HttpOnly" in h for h in set_cookie_headers
    )
    assert any(h.startswith(f"{keycloak_oauth.REFRESH_COOKIE}=new-refresh") for h in set_cookie_headers)
    assert any(h.startswith(f"{keycloak_oauth.ID_TOKEN_COOKIE}=new-id") for h in set_cookie_headers)
    assert any(h.startswith(f"{auth_api.CSRF_COOKIE}=") and "HttpOnly" not in h for h in set_cookie_headers)
    # oauth_state cleared
    assert any(h.startswith(f"{keycloak_oauth.OAUTH_STATE_COOKIE}=") and "Max-Age=0" in h for h in set_cookie_headers)


def test_callback_502s_on_keycloak_token_error(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: _FakeTokenResponse(400, {"error": "invalid_grant"}))
    cookie = _stash_cookie(state="real-state", code_verifier="verifier123")
    resp = client.get(
        "/api/auth/keycloak/callback",
        params={"code": "bad-code", "state": "real-state"},
        cookies={keycloak_oauth.OAUTH_STATE_COOKIE: cookie},
    )
    assert resp.status_code == 502


class TestRefreshSession:
    def test_refresh_session_success(self, monkeypatch):
        monkeypatch.setattr(
            httpx, "post", lambda *a, **kw: _FakeTokenResponse(200, {"access_token": "refreshed-access"})
        )
        from fastapi import Response

        response = Response()
        token = keycloak_oauth.refresh_session("some-refresh-token", response, _settings)
        assert token == "refreshed-access"

    def test_refresh_session_raises_on_failure(self, monkeypatch):
        monkeypatch.setattr(httpx, "post", lambda *a, **kw: _FakeTokenResponse(400, {"error": "invalid_grant"}))
        from fastapi import Response

        with pytest.raises(keycloak_oauth.KeycloakOAuthError):
            keycloak_oauth.refresh_session("expired-refresh-token", Response(), _settings)


class TestEndSessionRedirectUrl:
    def test_includes_id_token_hint_when_present(self):
        url = keycloak_oauth.end_session_redirect_url("some-id-token", _settings)
        assert url.startswith(f"{_settings.keycloak_issuer}/protocol/openid-connect/logout?")
        assert "id_token_hint=some-id-token" in url
        assert "post_logout_redirect_uri=" in url

    def test_omits_id_token_hint_when_absent(self):
        url = keycloak_oauth.end_session_redirect_url(None, _settings)
        assert "id_token_hint" not in url


def test_refresh_endpoint_keycloak_backend_requires_refresh_cookie():
    from tests.conftest import make_token

    token = make_token(["vm-operator"])
    resp = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert "refresh token" in resp.json()["detail"]


def test_refresh_endpoint_keycloak_backend_success(monkeypatch):
    from tests.conftest import make_token

    monkeypatch.setattr(
        httpx, "post", lambda *a, **kw: _FakeTokenResponse(200, {"access_token": "refreshed-again"})
    )
    token = make_token(["vm-operator"])
    resp = client.post(
        "/api/auth/refresh",
        headers={"Authorization": f"Bearer {token}"},
        cookies={keycloak_oauth.REFRESH_COOKIE: "a-refresh-token"},
    )
    assert resp.status_code == 200
    assert resp.json()["access_token"] == "refreshed-again"
