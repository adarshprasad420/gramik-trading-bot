"""SQLite engine and session factory.

Foreign keys are off in SQLite unless this module turns them on. Every
connection, including ones opened by Streamlit, runs the pragma first.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import DATA_DIR, DATABASE_URL
from app.database.base import Base

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def make_engine(url: str | None = None) -> Engine:
    database_url = url or DATABASE_URL
    kwargs: dict = {}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in database_url:
            kwargs["poolclass"] = StaticPool

    engine = create_engine(database_url, **kwargs)
    if database_url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def get_engine() -> Engine:
    global _engine, _session_factory
    if _engine is None:
        if DATABASE_URL.startswith("sqlite:///"):
            DATA_DIR.mkdir(parents=True, exist_ok=True)
        _engine = make_engine()
        _session_factory = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    get_engine()
    assert _session_factory is not None
    return _session_factory


@contextmanager
def session_scope() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db(engine: Engine | None = None, *, seed: bool = True) -> Engine:
    """Create tables and, on an empty database, load the demo market."""
    from app.database.seed import seed_demo

    bound = engine or get_engine()
    Base.metadata.create_all(bound)
    if seed:
        factory = sessionmaker(bind=bound, expire_on_commit=False)
        session = factory()
        try:
            seed_demo(session)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    return bound


def reset_database() -> None:
    """Drop and recreate the local demo database."""
    global _engine, _session_factory
    engine = get_engine()
    Base.metadata.drop_all(engine)
    engine.dispose()
    _engine = None
    _session_factory = None
    init_db(seed=True)
