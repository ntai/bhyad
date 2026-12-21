from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..auth import User, require_operator, require_viewer
from ..config import get_settings
from ..db import get_session
from ..schemas import SwitchCreate, SwitchOut, SwitchPort
from ..vmbhyve import switches

router = APIRouter(prefix="/api/switches", tags=["switches"])


@router.get("", response_model=list[SwitchOut])
def get_switches(
    user: User = Depends(require_viewer), session: Session = Depends(get_session)
) -> list[SwitchOut]:
    settings = get_settings()
    return [SwitchOut.from_switch(s) for s in switches.list_switches(session, settings.datastore_paths)]


@router.post("", status_code=201, response_model=SwitchOut)
def create_switch(payload: SwitchCreate, user: User = Depends(require_operator)) -> SwitchOut:
    settings = get_settings()
    try:
        switch = switches.create_switch(
            settings.datastore_paths,
            payload.name,
            vlan=payload.vlan,
            addr=payload.addr,
            mtu=payload.mtu,
        )
    except switches.SwitchActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return SwitchOut.from_switch(switch)


@router.delete("/{name}", status_code=204)
def destroy_switch(
    name: str, user: User = Depends(require_operator), session: Session = Depends(get_session)
) -> None:
    settings = get_settings()
    try:
        switches.destroy_switch(session, settings.datastore_paths, name)
    except switches.SwitchActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{name}/ports", status_code=201, response_model=SwitchOut)
def add_port(
    name: str,
    payload: SwitchPort,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> SwitchOut:
    settings = get_settings()
    try:
        switch = switches.add_port(session, settings.datastore_paths, name, port=payload.port)
    except switches.SwitchActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return SwitchOut.from_switch(switch)


@router.delete("/{name}/ports/{port}", response_model=SwitchOut)
def remove_port(
    name: str,
    port: str,
    user: User = Depends(require_operator),
    session: Session = Depends(get_session),
) -> SwitchOut:
    settings = get_settings()
    try:
        switch = switches.remove_port(session, settings.datastore_paths, name, port=port)
    except switches.SwitchActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return SwitchOut.from_switch(switch)
