"""A file-based SQLite database must use the configured pool size (it used to fall back to SQLAlchemy's 5 + 10, which exhausted under load)."""
import importlib
import sys

from app.config import get_settings


def test_sqlite_file_uses_configured_pool(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'pool.db'}")
    get_settings.cache_clear()
    saved = sys.modules.pop("app.database", None)
    try:
        db = importlib.import_module("app.database")
        s = get_settings()
        assert db.engine.pool.size() == s.db_pool_size and db.engine.pool._max_overflow == s.db_max_overflow
        db.engine.dispose()
    finally:
        sys.modules.pop("app.database", None)
        if saved is not None:
            sys.modules["app.database"] = saved
        get_settings.cache_clear()