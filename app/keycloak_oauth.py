"""Backend-for-frontend OAuth2 Authorization Code + PKCE exchange with
Keycloak — the browser never talks to Keycloak directly (no keycloak-js),
only to bhyad's own /api/auth/keycloak/* routes, so the resulting session
can live in an httpOnly cookie the same way the local backend's does
(see app/auth.py, app/api/auth.py). bhyad-frontend stays the same public
PKCE client documented in README.md's "Keycloak setup" — a public client's
token endpoint call is authenticated by the code_verifier, not a secret,
so there's nothing to reconfigure there; only public_url (now required
when auth.backend: keycloak — see app/config.py) needs to already be the
registered redirect_uri's origin.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets

import httpx
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse

from .config import Settings, get_settings

router = APIRouter(prefix="/api/auth/keycloak", tags=["auth"])

# Fixed convention (see README.md's "Keycloak setup" section, and the
# matching constant in app/main.py's /api/frontend-config) — not read
# from config, since it's not meant to vary per deployment.
_FRONTEND_CLIENT_ID = "bhyad-frontend"

OAUTH_STATE_COOKIE = "bhyad_oauth_state"
REFRESH_COOKIE = "bhyad_refresh"
ID_TOKEN_COOKIE = "bhyad_id_token"


class KeycloakOAuthError(Exception):
    """Keycloak's own token/authorize endpoint rejected something."""


def _require_keycloak_backend() -> None:
    if get_settings().auth_backend != "keycloak":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)


def _authorize_endpoint(settings: Settings) -> str:
    return f"{settings.keycloak_issuer}/protocol/openid-connect/auth"


def _token_endpoint(settings: Settings) -> str:
    return f"{settings.keycloak_issuer}/protocol/openid-connect/token"


def _end_session_endpoint(settings: Settings) -> str:
    return f"{settings.keycloak_issuer}/protocol/openid-connect/logout"


def _callback_url(settings: Settings) -> str:
    return f"{settings.public_url}/api/auth/keycloak/callback"


def _code_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _safe_next_path(next_path: str | None) -> str:
    # Only ever a same-origin relative path — next comes from the login
    # request's own query string, so this is the one thing standing
    # between that and an open-redirect (e.g. next=https://evil.example).
    if next_path and next_path.startswith("/") and not next_path.startswith("//"):
        return next_path
    return "/"


@router.get("/login")
def keycloak_login(request: Request, next: str = "/") -> RedirectResponse:
    _require_keycloak_backend()
    settings = get_settings()

    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    stashed = base64.urlsafe_b64encode(
        json.dumps({"state": state, "code_verifier": code_verifier, "next": _safe_next_path(next)}).encode()
    ).decode()

    params = {
        "response_type": "code",
        "client_id": _FRONTEND_CLIENT_ID,
        "redirect_uri": _callback_url(settings),
        "scope": "openid",
        "state": state,
        "code_challenge": _code_challenge(code_verifier),
        "code_challenge_method": "S256",
    }
    redirect = RedirectResponse(url=f"{_authorize_endpoint(settings)}?{httpx.QueryParams(params)}")
    # Short-lived — this only needs to survive the redirect-out-and-back
    # round trip, not a real session; httpOnly keeps the code_verifier
    # (and thus the login) safe from any XSS on bhyad's own frontend.
    redirect.set_cookie(
        OAUTH_STATE_COOKIE,
        stashed,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/api/auth/keycloak",
        max_age=300,
    )
    return redirect


def _exchange_code_for_tokens(code: str, code_verifier: str, settings: Settings) -> dict:
    resp = httpx.post(
        _token_endpoint(settings),
        data={
            "grant_type": "authorization_code",
            "client_id": _FRONTEND_CLIENT_ID,
            "code": code,
            "redirect_uri": _callback_url(settings),
            "code_verifier": code_verifier,
        },
        timeout=10,
    )
    if resp.status_code != 200:
        raise KeycloakOAuthError(f"token exchange failed: {resp.text}")
    return resp.json()


@router.get("/callback")
def keycloak_callback(request: Request, code: str | None = None, state: str | None = None) -> RedirectResponse:
    _require_keycloak_backend()
    settings = get_settings()

    stashed_raw = request.cookies.get(OAUTH_STATE_COOKIE)
    if not stashed_raw or not code or not state:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="missing code/state")
    try:
        stashed = json.loads(base64.urlsafe_b64decode(stashed_raw))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid oauth state") from exc
    if not secrets.compare_digest(stashed.get("state", ""), state):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="state mismatch")

    try:
        tokens = _exchange_code_for_tokens(code, stashed["code_verifier"], settings)
    except KeycloakOAuthError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    redirect = RedirectResponse(url=_safe_next_path(stashed.get("next")))
    redirect.delete_cookie(OAUTH_STATE_COOKIE, path="/api/auth/keycloak")
    _set_keycloak_session_cookies(redirect, tokens, settings)
    return redirect


def _set_keycloak_session_cookies(response: Response, tokens: dict, settings: Settings) -> None:
    from .api.auth import CSRF_COOKIE
    from .auth import SESSION_COOKIE

    cookie_kwargs = {"httponly": True, "secure": settings.cookie_secure, "samesite": "lax"}
    response.set_cookie(SESSION_COOKIE, tokens["access_token"], path="/", **cookie_kwargs)
    if tokens.get("refresh_token"):
        response.set_cookie(REFRESH_COOKIE, tokens["refresh_token"], path="/api/auth", **cookie_kwargs)
    if tokens.get("id_token"):
        response.set_cookie(ID_TOKEN_COOKIE, tokens["id_token"], path="/api/auth", **cookie_kwargs)
    response.set_cookie(
        CSRF_COOKIE, secrets.token_urlsafe(32), httponly=False, secure=settings.cookie_secure, samesite="lax", path="/"
    )


def refresh_session(refresh_token: str, response: Response, settings: Settings) -> str:
    """Used by app/api/auth.py's generic POST /api/auth/refresh when
    auth_backend is keycloak — exchanges the refresh_token cookie for a
    fresh access token (and re-sets it if Keycloak rotated it; by default
    it doesn't, so the cookie is just left alone in that case)."""
    resp = httpx.post(
        _token_endpoint(settings),
        data={
            "grant_type": "refresh_token",
            "client_id": _FRONTEND_CLIENT_ID,
            "refresh_token": refresh_token,
        },
        timeout=10,
    )
    if resp.status_code != 200:
        raise KeycloakOAuthError(f"refresh failed: {resp.text}")
    tokens = resp.json()
    _set_keycloak_session_cookies(response, tokens, settings)
    return tokens["access_token"]


def end_session_redirect_url(id_token: str | None, settings: Settings) -> str:
    """Where POST /api/auth/logout sends the browser next, under the
    keycloak backend — ending the IdP's own session too, with
    id_token_hint so Keycloak skips its "do you want to log out?"
    confirmation (the same fix the old keycloak-js code needed, just
    performed server-side now — see git history on providers/auth.ts)."""
    params = {"post_logout_redirect_uri": f"{settings.public_url}/login", "client_id": _FRONTEND_CLIENT_ID}
    if id_token:
        params["id_token_hint"] = id_token
    return f"{_end_session_endpoint(settings)}?{httpx.QueryParams(params)}"
