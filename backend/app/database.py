import threading
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
_url = settings.sqlalchemy_database_url
_is_sqlite = _url.startswith("sqlite")
_kwargs: dict = {"pool_pre_ping": True}
if _is_sqlite:
    _kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    if ":memory:" not in _url:  # a file database defaults to a tiny pool (5 + 10 overflow): under load requests wait 30 s for a connection
        _kwargs.update(pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow)
else:
    _kwargs.update(pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow, pool_recycle=1800)
engine = create_engine(_url, **_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

# SQLite serialises writers; this lock keeps parallel graph nodes from interleaving writes.
db_lock = threading.RLock()


if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - trivial
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


if settings.enable_rls and not _is_sqlite:
    @event.listens_for(SessionLocal, "after_begin")
    def _set_tenant(session, _transaction, connection):
        org_id = session.info.get("org_id")
        if org_id:
            connection.execute(text("SELECT set_config('app.current_org', :org, true), set_config('app.bypass_rls', 'off', true)"), {"org": org_id})
        elif session.info.get("bypass_rls"):
            connection.execute(text("SELECT set_config('app.bypass_rls', 'on', true)"))


def scope_to_org(db: Session, org_id: str) -> None:
    """Narrow a request session to one tenant. Before authentication a request session runs with RLS bypassed (it can only look up
    credentials); once the caller is known the session is pinned to their organisation for the rest of the request."""
    db.info["org_id"] = org_id
    db.info.pop("bypass_rls", None)
    if settings.enable_rls and not _is_sqlite:
        db.execute(text("SELECT set_config('app.current_org', :org, true), set_config('app.bypass_rls', 'off', true)"), {"org": org_id})


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    if settings.enable_rls and not _is_sqlite:
        db.info["bypass_rls"] = True  # unauthenticated lookups only; get_current_user() calls scope_to_org()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope(org_id: str | None = None, bypass_rls: bool = False) -> Generator[Session, None, None]:
    """Short-lived session for workers/engine code. Commits on success, rolls back on error."""
    session = SessionLocal()
    if org_id:
        session.info["org_id"] = org_id
    if bypass_rls:
        session.info["bypass_rls"] = True
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def db_ping() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False