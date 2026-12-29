from __future__ import annotations

from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import HTTPBearer, OAuth2AuthorizationCodeBearer
from jwt import PyJWKClient

from . import auth_local
from .config import get_settings

_settings = get_settings()

# Only one of these two schemes is actually used, chosen by auth_backend
# below — each is constructed unconditionally because FastAPI's Security()
# needs an instance at import time, and OAuth2AuthorizationCodeBearer
# would fail eagerly against a possibly-unset keycloak_issuer under the
# "local" backend if it depended on one.
_oauth2_scheme = OAuth2AuthorizationCodeBearer(
    authorizationUrl=f"{_settings.keycloak_issuer}/protocol/openid-connect/auth",
    tokenUrl=f"{_settings.keycloak_issuer}/protocol/openid-connect/token",
)
_bearer_scheme = HTTPBearer()

_jwks_client = PyJWKClient(_settings.keycloak_jwks_url) if _settings.auth_backend == "keycloak" else None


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


if _settings.auth_backend == "local":

    def get_current_user(creds=Security(_bearer_scheme)) -> User:
        return _get_current_user_local(creds.credentials)

else:

    def get_current_user(token: str = Security(_oauth2_scheme)) -> User:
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
