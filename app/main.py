from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api.disks import router as disks_router
from .api.host import router as host_router
from .api.isos import router as isos_router
from .api.settings import router as settings_router
from .api.switches import router as switches_router
from .api.vms import router as vms_router
from .config import get_settings
from .db import init_db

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

init_db()


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}
