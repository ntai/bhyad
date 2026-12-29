from __future__ import annotations

import grp
import os
import pwd
import time

import jwt
import pam

from .config import Settings

_ALGORITHM = "HS256"
_TOKEN_TTL_SECONDS = 24 * 60 * 60


def pam_authenticate(username: str, password: str, settings: Settings) -> bool:
    return pam.pam().authenticate(username, password, service=settings.local_auth_pam_service)


def is_in_access_group(username: str, settings: Settings) -> bool:
    try:
        pw = pwd.getpwnam(username)
        group_gid = grp.getgrnam(settings.local_auth_group).gr_gid
    except KeyError:
        return False
    # os.getgrouplist, not grp.getgrnam(...).gr_mem — the latter only
    # lists *supplementary* members, missing anyone whose primary group
    # is the access group.
    return group_gid in os.getgrouplist(username, pw.pw_gid)


def issue_token(username: str, settings: Settings) -> str:
    now = int(time.time())
    claims = {
        "sub": username,
        "roles": [settings.role_operator],
        "iat": now,
        "exp": now + _TOKEN_TTL_SECONDS,
    }
    return jwt.encode(claims, settings.local_auth_secret, algorithm=_ALGORITHM)


def decode_token(token: str, settings: Settings) -> dict:
    return jwt.decode(token, settings.local_auth_secret, algorithms=[_ALGORITHM])


def refresh_token(username: str, settings: Settings) -> str:
    """Re-signs a fresh token for a subject whose *current* token has
    already passed get_current_user's own expiry check — no second PAM/
    group check here, just a renewed exp (sliding session), so a user
    actively using the app doesn't get logged out mid-use without bhyad
    needing full OAuth2 refresh-token machinery."""
    return issue_token(username, settings)
