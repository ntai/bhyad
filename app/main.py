from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import keycloak_admin
from .api.disks import router as disks_router
from .api.host import router as host_router
from .api.isos import router as isos_router
from .api.settings import router as settings_router
from .api.switches import router as switches_router
from .api.users import router as users_router
from .api.vms import router as vms_router
from .config import get_settings
from .db import init_db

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
app.include_router(switches_router)
app.include_router(host_router)
app.include_router(disks_router)
app.include_router(settings_router)
app.include_router(users_router)

init_db()

try:
    keycloak_admin.sync_smtp_settings(get_settings())
except Exception:
    # Users portal (keycloak_admin/smtp) is optional — a Keycloak hiccup
    # or not-yet-configured admin client must not block the app starting.
    logger.warning("failed to sync SMTP settings into Keycloak", exc_info=True)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}
