from __future__ import annotations

from pydantic import BaseModel

from .vmbhyve.guest import Guest, GuestStatus


class VncOut(BaseModel):
    listen: str
    port: int
    resolution: str | None


class VmSummary(BaseModel):
    name: str
    status: GuestStatus
    cpu: str | None
    memory: str | None
    loader: str | None

    @classmethod
    def from_guest(cls, guest: Guest) -> VmSummary:
        return cls(
            name=guest.name,
            status=guest.status,
            cpu=guest.cpu,
            memory=guest.memory,
            loader=guest.loader,
        )


class VmDetail(VmSummary):
    uuid: str | None
    vnc: VncOut | None
    config: dict[str, str]

    @classmethod
    def from_guest(cls, guest: Guest) -> VmDetail:
        return cls(
            name=guest.name,
            status=guest.status,
            cpu=guest.cpu,
            memory=guest.memory,
            loader=guest.loader,
            uuid=guest.uuid,
            vnc=VncOut(**guest.vnc.__dict__) if guest.vnc else None,
            config=guest.config,
        )
