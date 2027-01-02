from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import JailRecord


def get_jail(session: Session, name: str) -> JailRecord | None:
    return session.get(JailRecord, name)


def list_jail_names(session: Session) -> list[str]:
    return list(session.scalars(select(JailRecord.name).order_by(JailRecord.name)))


def list_autostart_names(session: Session) -> list[str]:
    return list(
        session.scalars(
            select(JailRecord.name).where(JailRecord.autostart.is_(True)).order_by(JailRecord.name)
        )
    )


def insert_jail(session: Session, jail: JailRecord) -> None:
    session.add(jail)
    session.commit()


def delete_jail(session: Session, name: str) -> None:
    jail = session.get(JailRecord, name)
    if jail is not None:
        session.delete(jail)
        session.commit()


def set_autostart(session: Session, name: str, enabled: bool) -> None:
    jail = session.get(JailRecord, name)
    if jail is not None:
        jail.autostart = enabled
        session.commit()
