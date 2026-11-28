"""Integration tests against a REAL PostgreSQL server.

Enable with:  TEST_PG_ADMIN_URL=postgresql+psycopg://agentops:agentops@localhost:5432/postgres  pytest tests/integration
(the role needs CREATEDB; superuser is needed for the RLS role test). Without it these tests are skipped, never faked.
Optional: PG_RESTART_CMD="<shell command that restarts the server>" enables the restart-persistence test.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
ADMIN_URL = os.environ.get("TEST_PG_ADMIN_URL", "")


def pytest_collection_modifyitems(config, items):
    if ADMIN_URL:
        return
    skip = pytest.mark.skip(reason="set TEST_PG_ADMIN_URL to run PostgreSQL integration tests")
    for item in items:
        if "tests/integration" in str(item.fspath).replace("\\", "/") and "test_redis" not in str(item.fspath):
            item.add_marker(skip)


def url_for(dbname: str) -> str:
    return make_url(ADMIN_URL).set(database=dbname).render_as_string(hide_password=False)


def alembic(db_url: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": db_url, "PYTHONPATH": str(ROOT / "backend"), "APP_ENV": "development"}
    env.pop("TEST_DATABASE_URL", None)
    res = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
    if check and res.returncode != 0:
        raise AssertionError(f"alembic {' '.join(args)} failed:\n{res.stdout}\n{res.stderr}")
    return res


class TempDb:
    def __init__(self) -> None:
        self.name = f"agentops_it_{uuid.uuid4().hex[:10]}"
        self.url = url_for(self.name)
        self._admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
        with self._admin.connect() as c:
            c.execute(text(f'CREATE DATABASE "{self.name}"'))
        self.engine = create_engine(self.url, pool_pre_ping=True)

    def recreate(self) -> None:
        self.engine.dispose()
        with self._admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)'))
            c.execute(text(f'CREATE DATABASE "{self.name}"'))
        self.engine = create_engine(self.url, pool_pre_ping=True)

    def drop(self) -> None:
        self.engine.dispose()
        with self._admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)'))
        self._admin.dispose()


@pytest.fixture()
def tempdb():
    db = TempDb()
    try:
        yield db
    finally:
        db.drop()


@pytest.fixture()
def migrated(tempdb):
    alembic(tempdb.url, "upgrade", "head")
    return tempdb


def make_org_with_agent(session, name: str):
    """ORM inserts (so Python-side defaults apply). Returns (org_id, agent_id)."""
    from app.models import Agent, Organization
    org = Organization(name=name)
    session.add(org)
    session.flush()
    agent = Agent(organization_id=org.id, name=f"{name}-agent", role="writer")
    session.add(agent)
    session.flush()
    return org.id, agent.id
