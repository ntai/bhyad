from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import keycloak_admin
from .api.disks import router as disks_router
from .api.host import router as host_router
from .api.isos import router as isos_router
from .api.presets import router as presets_router
from .api.settings import router as settings_router
from .api.switches import router as switches_router
from .api.users import router as users_router
from .api.vms import router as vms_router
from .config import get_settings
from .db import get_session_factory, init_db
from .storage import template_repo
from .vmbhyve.migration import sweep_import_untracked_guests

logger = logging.getLogger(__name__)

app = FastAPI(title="bhyad", summary="Lightweight bhyve/vm-bhyve management API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(vms_router)
app.include_router(isos_router)
app.include_router(presets_router)
app.include_router(switches_router)
app.include_router(host_router)
app.include_router(disks_router)
app.include_router(settings_router)
app.include_router(users_router)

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
