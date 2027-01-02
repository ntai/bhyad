from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import keycloak_admin
from .api.auth import CSRF_COOKIE
from .api.auth import router as auth_router
from .api.console import router as console_router
from .api.disks import router as disks_router
from .api.host import router as host_router
from .api.isos import router as isos_router
from .api.jails import _releases_router as jail_releases_router
from .api.jails import router as jails_router
from .api.presets import router as presets_router
from .api.settings import router as settings_router
from .api.switches import router as switches_router
from .api.users import router as users_router
from .api.vms import router as vms_router
from .auth import SESSION_COOKIE
from .config import get_settings
from .db import get_session_factory, init_db
from .keycloak_oauth import router as keycloak_oauth_router
from .schemas import FrontendConfigOut
from .storage import template_repo
from .vmbhyve.migration import sweep_import_untracked_guests

logger = logging.getLogger(__name__)

app = FastAPI(title="bhyad", summary="Lightweight bhyve/vm-bhyve management API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
    # Needed for the session/CSRF cookies to actually be sent/accepted
    # against the separate Vite dev server (cross-origin from the API) —
    # browsers refuse a credentialed cross-origin request's response
    # without this, and allow_origins is already a concrete list (never
    # "*"), which is the other half of that requirement.
    allow_credentials=True,
)

# Routes that authenticate via a cookie are the ones a cross-site page
# could get the browser to auto-replay — a request already carrying its
# own Authorization header isn't (that requires JS the attacker's page
# doesn't have), and a request with no session cookie at all isn't going
# to be cookie-authenticated regardless (either the route doesn't need
# auth at all — e.g. vms.phone_home, deliberately unauthenticated — or
# it'll 401 on its own), so only an actual incoming session cookie with
# no Authorization header needs the double-submit check.
_CSRF_PROTECTED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# /api/auth/login itself must stay exempt: it doesn't consume an existing
# session's privilege (the whole point of CSRF protection), and a *stale*
# bhyad_session cookie — left over from a session that expired without an
# explicit logout — would otherwise still be enough to trip the check
# above on the very next login attempt, since authProvider.login's fetch
# has no CSRF cookie of its own to echo back yet. Confirmed the hard way
# on hathor: an expired session redirected to /login, and the login POST
# that followed 403'd until the stale cookie happened to fall out.
_CSRF_EXEMPT_PATHS = {"/api/auth/login"}


@app.middleware("http")
async def _csrf_protect(request: Request, call_next):
    if (
        request.method in _CSRF_PROTECTED_METHODS
        and request.url.path.startswith("/api/")
        and request.url.path not in _CSRF_EXEMPT_PATHS
        and "authorization" not in request.headers
        and SESSION_COOKIE in request.cookies
    ):
        cookie_token = request.cookies.get(CSRF_COOKIE)
        header_token = request.headers.get("x-csrf-token")
        if not cookie_token or not header_token or cookie_token != header_token:
            return JSONResponse({"detail": "missing or invalid CSRF token"}, status_code=403)
    return await call_next(request)


app.include_router(auth_router)
app.include_router(keycloak_oauth_router)
app.include_router(vms_router)
app.include_router(console_router)
app.include_router(isos_router)
app.include_router(presets_router)
app.include_router(switches_router)
app.include_router(host_router)
app.include_router(disks_router)
app.include_router(settings_router)
app.include_router(users_router)
app.include_router(jails_router)
app.include_router(jail_releases_router)

init_db()

# One-time-per-guest, safe-to-rerun-every-start import of any guest that
# only exists as a .conf file so far (see migration.py) — runs
# synchronously, before uvicorn ever starts serving requests, same
# timing guarantee init_db() above already relies on. Reads .conf files
# and writes database rows only; never touches /dev/vmm, a running
# bhyve process, taps, or any other guest runtime file, which is why
# this is safe to run against already-running guests on every restart.
_migration_session = get_session_factory()()
try:
    for _result in sweep_import_untracked_guests(_migration_session, get_settings().datastore_paths):
        logger.info(
            "imported guest %s (%d disks, %d networks, unknown .conf keys: %s)",
            _result.name,
            _result.disks_imported,
            _result.networks_imported,
            _result.unknown_keys,
        )
finally:
    _migration_session.close()

try:
    keycloak_admin.sync_smtp_settings(get_settings())
except Exception:
    # Users portal (keycloak_admin/smtp) is optional — a Keycloak hiccup
    # or not-yet-configured admin client must not block the app starting.
    logger.warning("failed to sync SMTP settings into Keycloak", exc_info=True)

try:
    template_repo.sync(get_settings())
except template_repo.TemplateRepoError as exc:
    # template_repo_url is optional (unset raises this same error, logged
    # at debug rather than warning since "not configured" isn't trouble);
    # a real git failure (unreachable remote, bad URL) also must not block
    # startup — the existing (if any) synced templates just go stale
    # until the next successful sync.
    logger.debug("template repo sync skipped/failed: %s", exc)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


# Lets the committed frontend bundle (app/static/, same JS on every
# install — see pyproject.toml's `include`) resolve the Keycloak it
# should actually log into at page-load time, rather than whatever was
# baked in via VITE_KEYCLOAK_* at build time — one build only ever
# pointed at one Keycloak origin otherwise, defeating the point of
# shipping a single generic build via the FreeBSD port. The frontend
# client id is a fixed convention (see README's "Keycloak setup"
# section), not something that varies per host, so it's hardcoded here
# rather than read from config.
_FRONTEND_CLIENT_ID = "bhyad-frontend"


@app.get("/api/frontend-config", response_model=FrontendConfigOut)
def frontend_config() -> FrontendConfigOut:
    settings = get_settings()
    vm_poll_interval_ms = settings.vm_poll_interval_seconds * 1000
    if settings.auth_backend != "keycloak":
        return FrontendConfigOut(
            auth_backend=settings.auth_backend,
            keycloak_url=None,
            keycloak_realm=None,
            keycloak_client_id=None,
            vm_poll_interval_ms=vm_poll_interval_ms,
        )
    url, _, realm = settings.keycloak_issuer.rpartition("/realms/")
    return FrontendConfigOut(
        auth_backend=settings.auth_backend,
        keycloak_url=url,
        keycloak_realm=realm,
        keycloak_client_id=_FRONTEND_CLIENT_ID,
        vm_poll_interval_ms=vm_poll_interval_ms,
    )


# The pre-built frontend (see pyproject.toml's `include` and
# deploy/freebsd/README.md) — gated on the directory actually existing
# so a dev checkout that never ran the frontend build just doesn't
# register this route at all, same "hidden if unconfigured" pattern as
# smtp/keycloak_admin/template_dir, just keyed off a packaged directory
# rather than a config value. Registered last so every literal route
# and /api/*-prefixed router above always wins over this catch-all
# (Starlette matches routes in registration order).
_STATIC_DIR = Path(__file__).parent / "static"

if _STATIC_DIR.is_dir():

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_frontend(full_path: str) -> FileResponse:
        # Don't let a bad /api/... path quietly 200 with the SPA shell —
        # only fall back to index.html for things that are actually
        # frontend routes, same as nginx's own try_files does for the
        # manually-deployed pharaoh setup.
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404)
        # full_path is unsanitized user input — resolve and confirm it's
        # still inside _STATIC_DIR before treating it as a real file, so
        # a crafted "../../etc/passwd"-style path can't escape the
        # static directory instead of just falling back to index.html.
        candidate = (_STATIC_DIR / full_path).resolve()
        if candidate.is_relative_to(_STATIC_DIR.resolve()) and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(_STATIC_DIR / "index.html")


if __name__ == "__main__":
    # Invoked as `python -m app.main` by the rc.d script — host/port are
    # config-file settings (bhyad.yaml's server.host/server.port), not an
    # rc.d sysrc var, so this is the one place that needs to read them
    # and actually bind. `make run`'s own dev-mode invocation bypasses
    # this entirely (plain `uvicorn app.main:app --reload`, always
    # 127.0.0.1) since --reload needs an import-string target anyway.
    import uvicorn

    _settings = get_settings()
    uvicorn.run(app, host=_settings.host, port=_settings.port)
