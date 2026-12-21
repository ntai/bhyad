from __future__ import annotations

from functools import lru_cache
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine():
    url = get_settings().database_url
    if url.startswith("sqlite"):
        # Tests use a single shared in-memory sqlite database; StaticPool
        # keeps the one connection alive across the whole process instead
        # of handing out a fresh (empty) :memory: db per checkout.
        engine = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
        # SQLite doesn't enforce FOREIGN KEY constraints unless told to,
        # per connection — unlike Postgres, which always does. Without
        # this, a flush-ordering bug (a child row inserted before its
        # parent in the same transaction) passes silently here and only
        # fails for real once it hits production — confirmed the hard
        # way with GuestDisk/GuestRecord. Enabling it here closes that
        # gap for every other FK across every other table too.
        event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        return engine
    return create_engine(url)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine())


def init_db() -> None:
    # create_all() only ever creates tables that don't exist yet — it
    # never alters an existing table's columns. Fine for now (no
    # migration framework like Alembic is set up), since every model
    # change so far has only ever added new tables; altering an existing
    # one's columns would need a hand-written migration or manual DB
    # surgery, not this.
    Base.metadata.create_all(get_engine())


def get_session() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
