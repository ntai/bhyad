from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import GuestDisk, GuestNetwork, GuestRecord


def get_guest(session: Session, name: str) -> GuestRecord | None:
    return session.get(GuestRecord, name)


def list_guest_names(session: Session) -> list[str]:
    return list(session.scalars(select(GuestRecord.name).order_by(GuestRecord.name)))


def list_autostart_names(session: Session) -> list[str]:
    return list(
        session.scalars(
            select(GuestRecord.name).where(GuestRecord.autostart.is_(True)).order_by(GuestRecord.name)
        )
    )


def list_disks(session: Session, name: str) -> list[GuestDisk]:
    return list(
        session.scalars(
            select(GuestDisk).where(GuestDisk.guest_name == name).order_by(GuestDisk.disk_index)
        )
    )


def list_networks(session: Session, name: str) -> list[GuestNetwork]:
    return list(
        session.scalars(
            select(GuestNetwork)
            .where(GuestNetwork.guest_name == name)
            .order_by(GuestNetwork.network_index)
        )
    )


def insert_guest(
    session: Session, guest: GuestRecord, disks: list[GuestDisk], networks: list[GuestNetwork]
) -> None:
    """Inserts a new guest with its disks/networks as one transaction —
    a crash partway through rolls back to nothing rather than a guest
    row left with no disks.

    The explicit flush() between the parent and child adds is load-
    bearing against Postgres: without a relationship() configured
    between GuestRecord and GuestDisk/GuestNetwork (deliberately, to
    match this codebase's existing no-ORM-relationships style), nothing
    tells SQLAlchemy's unit of work that the child inserts depend on the
    parent one, so a single flush can emit them in either order — a
    child row referencing a guest_name FK that doesn't exist *yet* in
    this same transaction fails immediately under Postgres (confirmed
    the hard way; SQLite's default FK enforcement is lenient enough to
    never have caught this in tests). Flushing the guest row first
    guarantees it's actually there before any child row that points at
    it is ever sent."""
    session.add(guest)
    session.flush()
    session.add_all(disks)
    session.add_all(networks)
    session.commit()


def delete_guest(session: Session, name: str) -> None:
    """Deletes a guest's disk/network rows before its own row, in one
    transaction — there's no DB-level ON DELETE CASCADE (see models.py's
    GuestDisk/GuestNetwork — a deliberate choice to keep cross-table
    integrity visible in Python rather than implicit in schema DDL, same
    as the rest of this codebase), so this ordering is load-bearing:
    deleting the parent row first would raise an IntegrityError against
    the still-live child rows."""
    for disk in list_disks(session, name):
        session.delete(disk)
    for network in list_networks(session, name):
        session.delete(network)
    guest = session.get(GuestRecord, name)
    if guest is not None:
        session.delete(guest)
    session.commit()


def set_autostart(session: Session, name: str, enabled: bool) -> None:
    guest = session.get(GuestRecord, name)
    if guest is not None:
        guest.autostart = enabled
        session.commit()
