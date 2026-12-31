from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from ruamel.yaml import YAML

# FreeBSD ports/packages conventionally keep a service's config at
# /usr/local/etc/<name>/<name>.conf; bhyad uses YAML instead (a mapping
# can hold the database connection, Keycloak settings, roles, and CORS
# origins all in one place, more legibly than a flat key=value .conf).
# BHYAD_CONFIG overrides the path — mainly so tests can point at a
# throwaway file instead of the real, root-owned production one.
_CONFIG_PATH_ENV = "BHYAD_CONFIG"
_DEFAULT_CONFIG_PATH = "/usr/local/etc/bhyad/bhyad.yaml"

_yaml = YAML(typ="safe")

# The templates/ directory at the repo root, bundled as package data
# (pyproject.toml's `include`, confirmed landing as a sibling of app/ in
# the installed wheel — same relative layout a git checkout already
# has) so a fresh install has the built-in presets (debian-13,
# ubuntu-26.04, ...) available with zero config, same as app/static/'s
# frontend bundling in app/main.py. Always included in template_dirs
# below; a fresh install that never configures template_dirs: at all
# still isn't template-less.
_BUILTIN_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


def _config_path() -> Path:
    return Path(os.environ.get(_CONFIG_PATH_ENV, _DEFAULT_CONFIG_PATH))


def _load_config() -> dict:
    path = _config_path()
    if not path.is_file():
        raise RuntimeError(
            f"bhyad config file not found: {path} "
            f"(set {_CONFIG_PATH_ENV} to point elsewhere, e.g. for local dev)"
        )
    with path.open() as f:
        data = _yaml.load(f)
    return data or {}


def _sysrc(name: str) -> str | None:
    try:
        result = subprocess.run(
            ["sysrc", "-n", name], capture_output=True, text=True, timeout=5
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def _zfs_mountpoint(dataset: str) -> Path | None:
    try:
        result = subprocess.run(
            ["zfs", "list", "-H", "-o", "mountpoint", dataset],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    mountpoint = result.stdout.strip()
    return Path(mountpoint) if mountpoint and mountpoint != "-" else None


def resolve_datastore_path(spec: str) -> Path | None:
    """Resolve a vm-bhyve datastore spec ("zfs:pool/vm" or a plain directory) to its mounted filesystem path."""
    if spec.startswith("zfs:"):
        return _zfs_mountpoint(spec.removeprefix("zfs:"))
    return Path(spec)


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    from_addr: str
    auth_username: str | None
    auth_password: str | None
    starttls: bool


@dataclass(frozen=True)
class PxeIsoConfig:
    label: str
    url: str
    filename: str


# Shipped as part of the standard deployment (see get_settings below) so
# every install offers these two PXE-via-CD-ROM options out of the box,
# the same "always available, no config needed" treatment template_dirs
# already gives _BUILTIN_TEMPLATES_DIR — a bhyad.yaml pxe_isos: entry
# with the same filename as one of these overrides it (different url for
# the same target, e.g. an internal mirror); anything else just adds to
# this list rather than replacing it.
_BUILTIN_PXE_ISOS: list[PxeIsoConfig] = [
    PxeIsoConfig(
        label="netboot.xyz (menu)", url="https://boot.netboot.xyz/ipxe/netboot.xyz.iso", filename="netboot.xyz.iso"
    ),
    PxeIsoConfig(label="iPXE (plain PXE)", url="https://boot.ipxe.org/ipxe.iso", filename="ipxe.iso"),
]


@dataclass(frozen=True)
class CloudImagePreset:
    """A cloud-init-enabled distro image bhyad can download, cache, and
    deploy a VM straight from (see app/storage/cloud_images.py and
    app/vmbhyve/cloud_init.py) — no installer run, same mechanism real
    cloud providers use for "spin up a Linux box" (NoCloud cloud-init
    datasource, seeded from a generated cidata ISO)."""

    id: str
    label: str
    os_family: str  # "ubuntu" | "debian" — informational, for the UI
    url: str
    filename: str
    disk_size: str
    # Defaults a template (built-in, bhyad.yaml, or git-synced — see
    # app/storage/template_repo.py) can suggest for the deploy form's
    # "extra packages"/"first-boot commands" fields. Prefilled, not
    # merged — whatever the user submits at deploy time is what actually
    # runs, so this is never silently combined with it.
    packages: list[str] = field(default_factory=list)
    runcmd: list[str] = field(default_factory=list)
    # Free-text shown on the deploy form — what this template actually
    # gets you (default login user, auth method, anything else a user
    # would otherwise only discover by hitting it: e.g. "no password is
    # set, SSH key only" is exactly the thing that tripped someone up
    # before this field existed.
    description: str = ""

    @classmethod
    def from_mapping(cls, preset_id: str, data: dict) -> CloudImagePreset:
        """Shared with app/storage/template_repo.py's template.yaml parsing
        — bhyad.yaml's cloud_image_presets: entries and a git-synced
        template's manifest are the same shape, just read from different
        places. Raises KeyError if url/filename are missing; callers
        decide whether that should skip the entry or fail loudly."""
        return cls(
            id=preset_id,
            label=data.get("label", preset_id),
            os_family=data.get("os_family", ""),
            url=data["url"],
            filename=data["filename"],
            disk_size=data.get("disk_size", "20G"),
            packages=list(data.get("packages") or []),
            runcmd=list(data.get("runcmd") or []),
            description=data.get("description", ""),
        )


@dataclass(frozen=True)
class Settings:
    datastore_paths: list[Path]
    # Where app/main.py's own __main__ block (invoked as `python -m
    # app.main` by the rc.d script) binds uvicorn — the single source of
    # truth for this now, not a separate rc.d sysrc var, so it lives next
    # to every other deployment-shape setting. Defaults to localhost-only
    # (safe, matches every existing bhyad.yaml with no server: block);
    # set host: 0.0.0.0 to make the API reachable without a reverse proxy
    # in front.
    host: str
    port: int
    # Whether the session/CSRF cookies (app/auth.py, app/api/auth.py) get
    # the Secure attribute — browsers refuse to send a Secure cookie back
    # over plain HTTP, so this has to be false for any deployment with no
    # TLS in front of it yet. True by default (the safe choice for the
    # common case — a reverse proxy terminating TLS, or a https:// front
    # door directly).
    cookie_secure: bool
    # How often the VM list/detail pages re-poll (surfaced via
    # app/main.py's /api/frontend-config, read once at frontend
    # module-load — see providers/constants.ts) — the live %cpu column
    # (Guest.cpu_percent)
    # is the main reason this needs to be more than a one-time fetch.
    # Seconds, not ms, to match every other bhyad.yaml duration-ish value
    # being a plain human number; the frontend converts to ms itself.
    vm_poll_interval_seconds: int
    # "keycloak" (default, backward-compatible with every existing
    # bhyad.yaml) or "local" — see auth.py/auth_local.py. The keycloak_*
    # fields below are only required/meaningful for the former; the
    # local_auth_* fields only for the latter.
    auth_backend: str
    keycloak_issuer: str | None
    keycloak_audience: str | None
    keycloak_jwks_url: str | None
    local_auth_group: str
    local_auth_pam_service: str
    local_auth_secret: str | None
    # The one role marker User.roles carries under either backend — a
    # Keycloak realm/client role name for "keycloak", or just the fixed
    # claim both backends agree to put in User.roles once access is
    # granted for "local" (see auth_local.issue_token). There's no
    # separate viewer role any more — a single access gate (Keycloak role
    # or bhyad group membership) is now all-or-nothing.
    role_operator: str
    cors_origins: list[str]
    database_url: str
    # Both None unless keycloak_admin: is configured — the Users portal
    # (app/api/users.py) is optional, so a missing section must not break
    # the rest of the app at startup (contrast with keycloak.issuer above,
    # which every request needs and so raises immediately if absent).
    #
    # Authenticates as a real Keycloak user (password grant against the
    # master realm's built-in admin-cli client), not a service account —
    # confirmed empirically that service-account/client_credentials
    # tokens never pass this Keycloak instance's own Admin REST API
    # bearer-token check (introspection always reports them inactive,
    # reproducibly, across multiple clients and both the bhyad and master
    # realms), while a real user's password-grant token works correctly.
    # The user lives in master with only the bhyad-realm client's roles
    # (Keycloak's auto-generated cross-realm-management client), not any
    # master-admin privilege.
    keycloak_admin_username: str | None
    keycloak_admin_password: str | None
    smtp: SmtpSettings | None
    # Known-working netboot ISOs (e.g. netboot.xyz, plain iPXE) that the
    # Storage page offers to download on demand for PXE-via-CD-ROM
    # boot-priority (see actions.attach_iso's boot_first). Always starts
    # with _BUILTIN_PXE_ISOS (see there) so a fresh install isn't
    # empty-handed; any bhyad.yaml-configured pxe_isos: entries are
    # appended, overriding a builtin of the same filename.
    pxe_isos: list[PxeIsoConfig]
    # The bhyad.yaml cloud_image_presets: entries only — NOT merged with
    # template_dirs/template_repo_url's templates here;
    # app/storage/cloud_images.py's all_presets() does that three-way
    # merge (template_dirs < template_repo_url < this field), read fresh
    # on every call so a directory edit or "Sync now" doesn't need a
    # process restart to show up. No built-in presets are hardcoded in
    # Python any more — see templates/ at the repo root for the ones
    # bhyad ships with; always available via template_dirs below, no
    # config needed.
    cloud_image_presets: list[CloudImagePreset]
    # Local directories of templates/<id>/template.yaml manifests (app/
    # storage/template_repo.py's scan_templates_dir) — the non-git
    # counterpart to template_repo_url below. Always starts with
    # _BUILTIN_TEMPLATES_DIR (the repo's own templates/, bundled as
    # package data — see that constant's own comment) so a fresh
    # install isn't template-less; any bhyad.yaml-configured
    # template_dirs: entries are appended after it. Lets separate
    # template collections (e.g. a checkout of someone else's) be used
    # side by side — a later directory's preset wins over an earlier
    # one for the same id (see template_repo.list_local_dir_presets),
    # so a configured entry can override a built-in template by reusing
    # its id.
    template_dirs: list[Path]
    # Optional git repo of additional templates (app/storage/
    # template_repo.py) — None if unset, same "feature hidden if
    # unconfigured" pattern as keycloak_admin/smtp above.
    template_repo_url: str | None
    # bhyad's own externally-reachable base URL (e.g.
    # "https://bhyad.home.cleanwinner.com") — uvicorn defaults to binding
    # only 127.0.0.1 (see host above), so a deployed guest usually can't
    # reach it directly; this is what a preset-deployed guest's seed-ISO
    # "call home" step (see app/vmbhyve/cloud_init.py) POSTs its MAC/IP
    # back to, via whatever actually fronts this (reverse proxy, or
    # host: 0.0.0.0 directly). None disables call-home entirely — same
    # "feature hidden if unconfigured" pattern.
    public_url: str | None


def _vm_dirs_from_db(database_url: str) -> list[str] | None:
    """Best-effort read of the vm_dir Setting row (space-separated specs,
    same tokenization vm_list already uses — see app/storage/settings.py),
    using a throwaway engine rather than db.get_engine() — that would call
    back into get_settings() (not yet done computing, since we're inside
    it right now) and recurse forever. Any failure (fresh DB with no
    `settings` table yet, Postgres unreachable, ...) just means "not
    migrated yet, fall back to sysrc" rather than a hard error — this is a
    one-time bootstrap read, not something that should block the app over
    a transient DB hiccup."""
    try:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        from .models import Setting

        engine = create_engine(database_url)
        try:
            with Session(engine) as session:
                row = session.get(Setting, "vm_dir")
                return row.value.split() if row and row.value else None
        finally:
            engine.dispose()
    except Exception:
        return None


@lru_cache
def get_settings() -> Settings:
    config = _load_config()
    path_str = str(_config_path())

    auth_config = config.get("auth") or {}
    auth_backend = auth_config.get("backend", "keycloak")
    if auth_backend not in ("keycloak", "local"):
        raise RuntimeError(f"auth.backend must be 'keycloak' or 'local' in {path_str}, got {auth_backend!r}")

    public_url = config.get("public_url")

    issuer = audience = jwks_url = None
    local_auth_secret = None
    if auth_backend == "keycloak":
        keycloak = config.get("keycloak") or {}
        issuer = keycloak.get("issuer")
        audience = keycloak.get("audience")
        if not issuer or not audience:
            raise RuntimeError(
                f"keycloak.issuer and keycloak.audience are required in {path_str} "
                "(e.g. issuer: https://keycloak.example.com/realms/bhyad, audience: bhyad-api)"
            )
        if not public_url:
            raise RuntimeError(
                f"public_url is required in {path_str} when auth.backend is 'keycloak' — the "
                "backend-for-frontend OAuth2 flow (app/keycloak_oauth.py) needs its own "
                "externally-reachable base URL to register as Keycloak's redirect_uri/"
                "post_logout_redirect_uri (e.g. public_url: \"https://bhyad.example.com\")"
            )
        jwks_url = keycloak.get("jwks_url") or f"{issuer}/protocol/openid-connect/certs"
    else:
        local_auth_secret = auth_config.get("secret")
        if not local_auth_secret:
            raise RuntimeError(
                f"auth.secret is required in {path_str} when auth.backend is 'local' "
                "(e.g. secret: \"$(openssl rand -hex 32)\")"
            )
    local_auth_group = auth_config.get("group", "bhyad")
    local_auth_pam_service = auth_config.get("pam_service", "login")

    database_url = (config.get("database") or {}).get("url")
    if not database_url:
        raise RuntimeError(
            f"database.url is required in {path_str} "
            "(e.g. url: postgresql+psycopg://bhyad:<password>@localhost/bhyad)"
        )

    # vm_dir now lives in the database (see app/storage/settings.py) so
    # bhyad can run as its own daemon without editing /etc/rc.conf on
    # every change — sysrc is only a fallback for a host not yet migrated
    # via POST /api/settings/import. It can hold more than one datastore
    # (space-separated specs) — a guest can live in any of them, scanned
    # in this order (see guest.find_guest_datastore).
    specs = _vm_dirs_from_db(database_url) or ([_sysrc("vm_dir")] if _sysrc("vm_dir") else None) or ["/vm"]
    datastore_paths = [p for p in (resolve_datastore_path(spec) for spec in specs) if p is not None]
    if not datastore_paths:
        raise RuntimeError(f"none of the configured vm_dir datastore specs resolved: {specs!r}")

    roles = config.get("roles") or {}

    keycloak_admin = config.get("keycloak_admin") or {}
    keycloak_admin_username = keycloak_admin.get("username")
    keycloak_admin_password = keycloak_admin.get("password")

    smtp_config = config.get("smtp") or {}
    smtp = (
        SmtpSettings(
            host=smtp_config["host"],
            port=int(smtp_config.get("port", 25)),
            from_addr=smtp_config["from"],
            auth_username=smtp_config.get("auth_username"),
            auth_password=smtp_config.get("auth_password"),
            starttls=bool(smtp_config.get("starttls", False)),
        )
        if smtp_config.get("host") and smtp_config.get("from")
        else None
    )

    configured_pxe_isos = [
        PxeIsoConfig(label=item.get("label", item.get("filename", "")), url=item["url"], filename=item["filename"])
        for item in (config.get("pxe_isos") or [])
        if isinstance(item, dict) and item.get("url") and item.get("filename")
    ]
    configured_pxe_iso_filenames = {p.filename for p in configured_pxe_isos}
    pxe_isos = [p for p in _BUILTIN_PXE_ISOS if p.filename not in configured_pxe_iso_filenames] + configured_pxe_isos

    cloud_image_presets = [
        CloudImagePreset.from_mapping(item["id"], item)
        for item in (config.get("cloud_image_presets") or [])
        if isinstance(item, dict) and item.get("id") and item.get("url") and item.get("filename")
    ]

    template_dirs = [_BUILTIN_TEMPLATES_DIR] + [
        Path(p) for p in (config.get("template_dirs") or []) if p
    ]
    template_repo_url = config.get("template_repo_url")

    server = config.get("server") or {}
    host = server.get("host", "127.0.0.1")
    port = int(server.get("port", 8000))
    cookie_secure = bool(server.get("cookie_secure", True))
    vm_poll_interval_seconds = int(server.get("vm_poll_interval_seconds", 5))

    return Settings(
        datastore_paths=datastore_paths,
        host=host,
        port=port,
        cookie_secure=cookie_secure,
        vm_poll_interval_seconds=vm_poll_interval_seconds,
        auth_backend=auth_backend,
        keycloak_issuer=issuer,
        keycloak_audience=audience,
        keycloak_jwks_url=jwks_url,
        local_auth_group=local_auth_group,
        local_auth_pam_service=local_auth_pam_service,
        local_auth_secret=local_auth_secret,
        role_operator=roles.get("operator", "vm-operator"),
        cors_origins=list(
            config.get("cors_origins") or ["http://localhost:5173", "http://127.0.0.1:5173"]
        ),
        database_url=database_url,
        keycloak_admin_username=keycloak_admin_username,
        keycloak_admin_password=keycloak_admin_password,
        smtp=smtp,
        pxe_isos=pxe_isos,
        cloud_image_presets=cloud_image_presets,
        template_dirs=template_dirs,
        template_repo_url=template_repo_url,
        public_url=public_url,
    )
