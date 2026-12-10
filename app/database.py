"""SQLAlchemy engine/session wiring with an explicit configure step for tests."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator, Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker

Base = declarative_base()

_engine = None
_session_factory: Optional[sessionmaker] = None


def configure(url: Optional[str] = None) -> None:
    """(Re)build the engine and create tables. Tests pass a temp SQLite URL."""
    global _engine, _session_factory

    from app import config

    target = url or config.DATABASE_URL
    connect_args = {"check_same_thread": False} if target.startswith("sqlite") else {}
    _engine = create_engine(target, connect_args=connect_args, future=True)
    _session_factory = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(_engine)


def ensure_configured() -> None:
    if _engine is None:
        configure()


def get_session() -> Iterator[Session]:
    ensure_configured()
    assert _session_factory is not None
    session = _session_factory()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """A self-closing session for background jobs (no FastAPI dependency)."""
    ensure_configured()
    assert _session_factory is not None
    session = _session_factory()
    try:
        yield session
    finally:
        session.close()


def reset() -> None:
    """Drop the cached engine (used by tests between databases)."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None
