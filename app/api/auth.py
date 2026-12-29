from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from .. import auth_local
from ..auth import User, get_current_user
from ..config import get_settings
from ..schemas import LoginRequest, LoginResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _require_local_backend() -> None:
    if get_settings().auth_backend != "local":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest) -> LoginResponse:
    _require_local_backend()
    settings = get_settings()
    if not auth_local.pam_authenticate(payload.username, payload.password, settings):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid username or password")
    if not auth_local.is_in_access_group(payload.username, settings):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{payload.username!r} is not a member of the {settings.local_auth_group!r} group",
        )
    return LoginResponse(access_token=auth_local.issue_token(payload.username, settings))


@router.post("/refresh", response_model=LoginResponse)
def refresh(user: User = Depends(get_current_user)) -> LoginResponse:
    _require_local_backend()
    return LoginResponse(access_token=auth_local.refresh_token(user.subject, get_settings()))
