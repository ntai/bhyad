from __future__ import annotations

from typing import NoReturn

import httpx
from fastapi import APIRouter, Depends, HTTPException

from .. import keycloak_admin
from ..auth import User, require_operator
from ..config import get_settings
from ..schemas import UserCreate, UserOut, UserRoleUpdate

router = APIRouter(prefix="/api/users", tags=["users"])


def _reraise_as_http(exc: Exception) -> NoReturn:
    if isinstance(exc, keycloak_admin.KeycloakAdminNotConfigured):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if isinstance(exc, keycloak_admin.KeycloakAdminError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, httpx.HTTPStatusError):
        raise HTTPException(
            status_code=502, detail=f"Keycloak admin API error: {exc.response.text}"
        ) from exc
    if isinstance(exc, httpx.HTTPError):
        raise HTTPException(status_code=502, detail=f"Keycloak admin API unreachable: {exc}") from exc
    raise exc


@router.get("", response_model=list[UserOut])
def get_users(user: User = Depends(require_operator)) -> list[UserOut]:
    settings = get_settings()
    try:
        return [UserOut.from_record(r) for r in keycloak_admin.list_users(settings)]
    except Exception as exc:
        _reraise_as_http(exc)


@router.post("", status_code=201, response_model=UserOut)
def create_user(payload: UserCreate, user: User = Depends(require_operator)) -> UserOut:
    settings = get_settings()
    try:
        record = keycloak_admin.create_user(
            settings, username=payload.username, email=payload.email, role=payload.role
        )
    except Exception as exc:
        _reraise_as_http(exc)
    return UserOut.from_record(record)


@router.patch("/{user_id}", response_model=UserOut)
def update_user_role(
    user_id: str, payload: UserRoleUpdate, user: User = Depends(require_operator)
) -> UserOut:
    settings = get_settings()
    try:
        keycloak_admin.set_role(settings, user_id, payload.role)
        record = next((r for r in keycloak_admin.list_users(settings) if r.id == user_id), None)
    except Exception as exc:
        _reraise_as_http(exc)
    if record is None:
        raise HTTPException(status_code=404, detail="user not found")
    return UserOut.from_record(record)


@router.post("/{user_id}/reset-password", status_code=202)
def reset_password(user_id: str, user: User = Depends(require_operator)) -> dict[str, str]:
    settings = get_settings()
    try:
        keycloak_admin.send_reset_email(settings, user_id)
    except Exception as exc:
        _reraise_as_http(exc)
    return {"status": "sent"}


@router.delete("/{user_id}", status_code=204)
def delete_user(user_id: str, user: User = Depends(require_operator)) -> None:
    settings = get_settings()
    try:
        keycloak_admin.delete_user(settings, user_id)
    except Exception as exc:
        _reraise_as_http(exc)
