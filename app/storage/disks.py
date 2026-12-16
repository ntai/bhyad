from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import DiskDirectory


class DiskStorageError(RuntimeError):
    pass


def list_disk_directories(session: Session) -> list[str]:
    rows = session.scalars(select(DiskDirectory).order_by(DiskDirectory.path)).all()
    return [row.path for row in rows]


def add_disk_directory(session: Session, path: str) -> list[str]:
    """Registers a directory as a place VM disks can be created — same
    "just a list of directories" model as the ISO repo, deliberately not a
    managed storage-pool abstraction."""
    directory = Path(path)
    if not directory.is_dir():
        raise DiskStorageError(f"{path!r} is not a directory on this host")
    normalized = str(directory)
    exists = session.scalar(select(DiskDirectory).where(DiskDirectory.path == normalized))
    if exists is None:
        session.add(DiskDirectory(path=normalized))
        session.commit()
    return list_disk_directories(session)


def remove_disk_directory(session: Session, path: str) -> list[str]:
    session.query(DiskDirectory).filter(DiskDirectory.path == path).delete()
    session.commit()
    return list_disk_directories(session)
