from __future__ import annotations

from fastapi import FastAPI

from .api.vms import router as vms_router

app = FastAPI(title="freedash", summary="Lightweight bhyve/vm-bhyve management API")
app.include_router(vms_router)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}
