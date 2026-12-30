from __future__ import annotations

from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request, status
from jwt import PyJWKClient

from . import auth_local
from .config import get_settings

_settings = get_settings()

_jwks_client = PyJWKClient(_settings.keycloak_jwks_url) if _settings.auth_backend == "keycloak" else None

# The one cookie get_current_user reads when there's no Authorization
# header — see app/api/auth.py (sets it) and the CSRF middleware in
# app/main.py (only applies to requests authenticated this way, not
# ones carrying a manually-set bearer header).
SESSION_COOKIE = "bhyad_session"


@dataclass(frozen=True)
class User:
    subject: str
    username: str | None
    roles: frozenset[str]


def _get_current_user_keycloak(token: str) -> User:
    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=_settings.keycloak_audience,
            issuer=_settings.keycloak_issuer,
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"invalid token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    roles = set(claims.get("realm_access", {}).get("roles", []))
    client_roles = claims.get("resource_access", {}).get(_settings.keycloak_audience, {})
    roles.update(client_roles.get("roles", []))
    return User(
        subject=claims["sub"],
        username=claims.get("preferred_username"),
        roles=frozenset(roles),
    )


def _get_current_user_local(token: str) -> User:
    try:
        claims = auth_local.decode_token(token, _settings)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"invalid token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    return User(
        subject=claims["sub"],
        username=claims["sub"],
        roles=frozenset(claims.get("roles", [])),
    )


def _extract_token(request: Request) -> str | None:
    """Authorization header first (scripting/API-client use — see the
    README's curl examples, and tests/conftest.py's make_token — this
    path is completely unchanged by the cookie work below), falling back
    to the session cookie for browser clients that can't read it (it's
    httpOnly)."""
    auth_header = request.headers.get("authorization")
    if auth_header:
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() == "bearer" and token:
            return token
    return request.cookies.get(SESSION_COOKIE)


def get_current_user(request: Request) -> User:
    token = _extract_token(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if _settings.auth_backend == "local":
        return _get_current_user_local(token)
    return _get_current_user_keycloak(token)


def require_operator(user: User = Depends(get_current_user)) -> User:
    if _settings.role_operator not in user.roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"requires role {_settings.role_operator!r}",
        )
    return user


# There's no separate viewer tier any more (dropped app-wide, both
# backends) — kept as an alias rather than touched at every call site so
# every existing Depends(require_viewer) across app/api/*.py keeps
# working unchanged.
require_viewer = require_operator
