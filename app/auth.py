from __future__ import annotations

from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import OAuth2AuthorizationCodeBearer
from jwt import PyJWKClient

from .config import get_settings

_settings = get_settings()

oauth2_scheme = OAuth2AuthorizationCodeBearer(
    authorizationUrl=f"{_settings.keycloak_issuer}/protocol/openid-connect/auth",
    tokenUrl=f"{_settings.keycloak_issuer}/protocol/openid-connect/token",
)

_jwks_client = PyJWKClient(_settings.keycloak_jwks_url)


@dataclass(frozen=True)
class User:
    subject: str
    username: str | None
    roles: frozenset[str]


def get_current_user(token: str = Security(oauth2_scheme)) -> User:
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


def require_viewer(user: User = Depends(get_current_user)) -> User:
    if not user.roles & {_settings.role_viewer, _settings.role_operator}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"requires role {_settings.role_viewer!r} or {_settings.role_operator!r}",
        )
    return user


def require_operator(user: User = Depends(get_current_user)) -> User:
    if _settings.role_operator not in user.roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"requires role {_settings.role_operator!r}",
        )
    return user
