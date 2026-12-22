from __future__ import annotations

from dataclasses import dataclass

import httpx

from .config import Settings

# Admin operations (create/list/delete a handful of users) are rare
# compared to the VM-status hot path elsewhere in this app, so a token is
# fetched fresh per call rather than cached — simpler, and avoids ever
# acting on a stale/expired token.


class KeycloakAdminError(Exception):
    """Keycloak's Admin REST API returned an error for a request we made."""


class KeycloakAdminNotConfigured(KeycloakAdminError):
    """keycloak_admin.username/password aren't set in bhyad.yaml."""


@dataclass(frozen=True)
class UserRecord:
    id: str
    username: str
    email: str | None
    enabled: bool
    role: str | None  # "viewer" | "operator" | None


def _require_configured(settings: Settings) -> None:
    if not settings.keycloak_admin_username or not settings.keycloak_admin_password:
        raise KeycloakAdminNotConfigured(
            "keycloak_admin.username/password are not set in bhyad.yaml"
        )


def _base_url(settings: Settings) -> str:
    # settings.keycloak_issuer is e.g. "https://host/realms/bhyad" — strip
    # the "/realms/<realm>" suffix to get Keycloak's own base URL.
    base, _, _ = settings.keycloak_issuer.partition("/realms/")
    return base


def _realm(settings: Settings) -> str:
    _, _, realm = settings.keycloak_issuer.partition("/realms/")
    return realm


def _admin_url(settings: Settings, path: str = "") -> str:
    return f"{_base_url(settings)}/admin/realms/{_realm(settings)}{path}"


def _get_token(settings: Settings) -> str:
    # Password grant against master's built-in admin-cli (public) client,
    # as a real Keycloak user — not client_credentials/a service account.
    # Confirmed empirically: this Keycloak instance's Admin REST API
    # rejects every service-account token's bearer auth as inactive
    # (reproducibly, across multiple clients and both the bhyad and
    # master realms) while a real user's password-grant token is
    # accepted correctly. The user (bhyad-admin, in master) holds only
    # the bhyad-realm client's roles — scoped to managing just the
    # bhyad realm, not master-admin privilege.
    response = httpx.post(
        f"{_base_url(settings)}/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": settings.keycloak_admin_username,
            "password": settings.keycloak_admin_password,
        },
        timeout=10,
    )
    response.raise_for_status()
    return response.json()["access_token"]


def _admin_client(settings: Settings) -> httpx.Client:
    token = _get_token(settings)
    return httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=10)


def _role_repr(client: httpx.Client, settings: Settings, role_name: str) -> dict:
    response = client.get(_admin_url(settings, f"/roles/{role_name}"))
    response.raise_for_status()
    return response.json()


def list_users(settings: Settings) -> list[UserRecord]:
    _require_configured(settings)
    with _admin_client(settings) as client:
        users_resp = client.get(_admin_url(settings, "/users"), params={"max": 1000})
        users_resp.raise_for_status()
        users = users_resp.json()

        viewer_resp = client.get(
            _admin_url(settings, f"/roles/{settings.role_viewer}/users"), params={"max": 1000}
        )
        viewer_resp.raise_for_status()
        viewer_ids = {u["id"] for u in viewer_resp.json()}

        operator_resp = client.get(
            _admin_url(settings, f"/roles/{settings.role_operator}/users"), params={"max": 1000}
        )
        operator_resp.raise_for_status()
        operator_ids = {u["id"] for u in operator_resp.json()}

    def role_for(user_id: str) -> str | None:
        if user_id in operator_ids:
            return "operator"
        if user_id in viewer_ids:
            return "viewer"
        return None

    return [
        UserRecord(
            id=u["id"],
            username=u["username"],
            email=u.get("email"),
            enabled=u.get("enabled", True),
            role=role_for(u["id"]),
        )
        for u in users
    ]


def create_user(settings: Settings, *, username: str, email: str, role: str) -> UserRecord:
    _require_configured(settings)
    role_name = settings.role_operator if role == "operator" else settings.role_viewer
    with _admin_client(settings) as client:
        create_resp = client.post(
            _admin_url(settings, "/users"),
            json={
                "username": username,
                "email": email,
                "enabled": True,
                "requiredActions": ["UPDATE_PASSWORD"],
            },
        )
        if create_resp.status_code == 409:
            # Keycloak returns this 409 for either a username or an email
            # collision (checked independently) — its own errorMessage
            # says which, and they're easy to conflate: a duplicate email
            # on a brand-new username (e.g. reusing an existing user's
            # address) reads nothing like "username taken" to someone
            # debugging it, so pass Keycloak's own reason through instead
            # of always blaming the username.
            detail = create_resp.json().get("errorMessage", "")
            if "email" in detail.lower():
                raise KeycloakAdminError(f"email {email!r} is already in use by another user")
            raise KeycloakAdminError(f"user {username!r} already exists")
        create_resp.raise_for_status()
        user_id = create_resp.headers["Location"].rsplit("/", 1)[-1]

        role_repr = _role_repr(client, settings, role_name)
        client.post(
            _admin_url(settings, f"/users/{user_id}/role-mappings/realm"), json=[role_repr]
        ).raise_for_status()

        client.put(
            _admin_url(settings, f"/users/{user_id}/execute-actions-email"),
            json=["UPDATE_PASSWORD"],
        ).raise_for_status()

    return UserRecord(id=user_id, username=username, email=email, enabled=True, role=role)


def set_role(settings: Settings, user_id: str, role: str) -> None:
    _require_configured(settings)
    target_role_name = settings.role_operator if role == "operator" else settings.role_viewer
    other_role_name = settings.role_viewer if role == "operator" else settings.role_operator
    with _admin_client(settings) as client:
        other_repr = _role_repr(client, settings, other_role_name)
        client.request(
            "DELETE",
            _admin_url(settings, f"/users/{user_id}/role-mappings/realm"),
            json=[other_repr],
        ).raise_for_status()

        target_repr = _role_repr(client, settings, target_role_name)
        client.post(
            _admin_url(settings, f"/users/{user_id}/role-mappings/realm"), json=[target_repr]
        ).raise_for_status()


def send_reset_email(settings: Settings, user_id: str) -> None:
    _require_configured(settings)
    with _admin_client(settings) as client:
        client.put(
            _admin_url(settings, f"/users/{user_id}/execute-actions-email"),
            json=["UPDATE_PASSWORD"],
        ).raise_for_status()


def delete_user(settings: Settings, user_id: str) -> None:
    _require_configured(settings)
    with _admin_client(settings) as client:
        client.delete(_admin_url(settings, f"/users/{user_id}")).raise_for_status()


def sync_smtp_settings(settings: Settings) -> None:
    """Pushes bhyad.yaml's smtp: section into the realm's SMTP config —
    merged into the existing realm representation rather than replacing it
    outright, so unrelated realm settings aren't clobbered. No-op if either
    keycloak_admin or smtp isn't configured."""
    if settings.keycloak_admin_username is None or settings.smtp is None:
        return
    smtp = settings.smtp
    with _admin_client(settings) as client:
        realm_resp = client.get(_admin_url(settings))
        realm_resp.raise_for_status()
        realm = realm_resp.json()
        realm["smtpServer"] = {
            "host": smtp.host,
            "port": str(smtp.port),
            "from": smtp.from_addr,
            "starttls": "true" if smtp.starttls else "false",
            "auth": "true" if smtp.auth_username else "false",
            **({"user": smtp.auth_username, "password": smtp.auth_password} if smtp.auth_username else {}),
        }
        client.put(_admin_url(settings), json=realm).raise_for_status()
