from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse

from .. import auth_local, keycloak_oauth
from ..auth import SESSION_COOKIE, User, get_current_user
from ..config import Settings, get_settings
from ..schemas import LoginRequest, LoginResponse, UserMeOut

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Non-httpOnly on purpose — the double-submit CSRF pattern (see the CSRF
# middleware in app/main.py) needs the frontend to be able to read this
# one and echo it back as a header; bhyad_session itself stays httpOnly.
CSRF_COOKIE = "bhyad_csrf"


def _set_session_cookies(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, secure=settings.cookie_secure, samesite="lax", path="/"
    )
    response.set_cookie(
        CSRF_COOKIE,
        secrets.token_urlsafe(32),
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def _require_local_backend() -> None:
    if get_settings().auth_backend != "local":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, response: Response) -> LoginResponse:
    _require_local_backend()
    settings = get_settings()
    if not auth_local.pam_authenticate(payload.username, payload.password, settings):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid username or password")
    if not auth_local.is_in_access_group(payload.username, settings):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{payload.username!r} is not a member of the {settings.local_auth_group!r} group",
        )
    token = auth_local.issue_token(payload.username, settings)
    # Set for browser clients (httpOnly cookie, read by get_current_user's
    # Authorization-header-or-cookie fallback); still returned in the body
    # too for scripting/curl use exactly as before — the two paths are
    # independent, see app/auth.py's _extract_token.
    _set_session_cookies(response, token, settings)
    return LoginResponse(access_token=token)


@router.post("/refresh", response_model=LoginResponse)
def refresh(request: Request, response: Response, user: User = Depends(get_current_user)) -> LoginResponse:
    settings = get_settings()
    if settings.auth_backend == "local":
        token = auth_local.refresh_token(user.subject, settings)
        _set_session_cookies(response, token, settings)
        return LoginResponse(access_token=token)

    refresh_token = request.cookies.get(keycloak_oauth.REFRESH_COOKIE)
    if not refresh_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="no refresh token available")
    try:
        token = keycloak_oauth.refresh_session(refresh_token, response, settings)
    except keycloak_oauth.KeycloakOAuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    return LoginResponse(access_token=token)


@router.get("/logout")
def logout(request: Request) -> RedirectResponse:
    # A GET, not a POST: under the keycloak backend this has to end in a
    # real browser navigation to Keycloak's own end-session endpoint (an
    # external origin — fetch can't do that), so the frontend triggers
    # this the same way for both backends (window.location.assign), and
    # a top-level GET navigation is exactly what doesn't need the CSRF
    # check the mutating methods get (see app/main.py).
    settings = get_settings()
    if settings.auth_backend == "keycloak":
        id_token = request.cookies.get(keycloak_oauth.ID_TOKEN_COOKIE)
        redirect = RedirectResponse(url=keycloak_oauth.end_session_redirect_url(id_token, settings))
        redirect.delete_cookie(keycloak_oauth.REFRESH_COOKIE, path="/api/auth")
        redirect.delete_cookie(keycloak_oauth.ID_TOKEN_COOKIE, path="/api/auth")
    else:
        redirect = RedirectResponse(url="/login")
    redirect.delete_cookie(SESSION_COOKIE, path="/")
    redirect.delete_cookie(CSRF_COOKIE, path="/")
    return redirect


@router.get("/me", response_model=UserMeOut)
def me(user: User = Depends(get_current_user)) -> UserMeOut:
    return UserMeOut(subject=user.subject, username=user.username, roles=sorted(user.roles))
