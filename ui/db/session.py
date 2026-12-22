"""Engine, sessions and the append-only guards."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, make_url, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from ui.config import get_settings
from ui.db.models import Base

_ENGINES: dict[str, Engine] = {}

APPEND_ONLY_SQLITE = [
    """CREATE TRIGGER IF NOT EXISTS decisions_no_update BEFORE UPDATE ON decisions
       BEGIN SELECT RAISE(ABORT, 'decisions are append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS decisions_no_delete BEFORE DELETE ON decisions
       WHEN NOT EXISTS (SELECT 1 FROM case_deletions WHERE case_deletions.case_id = OLD.case_id)
       BEGIN SELECT RAISE(ABORT, 'decisions are append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS triage_decisions_no_update BEFORE UPDATE ON triage_decisions
       BEGIN SELECT RAISE(ABORT, 'triage decisions are append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS triage_decisions_no_delete BEFORE DELETE ON triage_decisions
       WHEN NOT EXISTS (SELECT 1 FROM case_deletions WHERE case_deletions.case_id = OLD.case_id)
       BEGIN SELECT RAISE(ABORT, 'triage decisions are append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
       BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
       BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS deletions_no_update BEFORE UPDATE ON case_deletions
       BEGIN SELECT RAISE(ABORT, 'deletion records are append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS deletions_no_delete BEFORE DELETE ON case_deletions
       BEGIN SELECT RAISE(ABORT, 'deletion records are append-only'); END""",
]


def get_engine() -> Engine:
    url = get_settings().database_url
    if url not in _ENGINES:
        is_sqlite = url.startswith("sqlite")
        engine = create_engine(url, connect_args={"check_same_thread": False} if is_sqlite else {})
        if is_sqlite:
            @event.listens_for(engine, "connect")
            def _pragmas(dbapi_conn, _record):
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA journal_mode=WAL")
                cur.close()
        Base.metadata.create_all(engine)
        if is_sqlite:
            with engine.begin() as conn:
                for stmt in APPEND_ONLY_SQLITE:
                    conn.execute(text(stmt))
        _ENGINES[url] = engine
    return _ENGINES[url]


def check_database() -> None:
    """Open (or create) the database and run one query. Raises if it cannot be reached; nothing is cached on failure,
    so the next page load tries again once the cause is fixed."""
    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))


def database_location() -> str:
    """The database URL with any password hidden, for error messages."""
    return make_url(get_settings().database_url).render_as_string(hide_password=True)


def reset_engines() -> None:
    for engine in _ENGINES.values():
        engine.dispose()
    _ENGINES.clear()


@contextmanager
def session_scope() -> Iterator[Session]:
    factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
