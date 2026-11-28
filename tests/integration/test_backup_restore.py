import os
import shutil
import subprocess

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from .conftest import TempDb, alembic, make_org_with_agent


def _pg_env(url: str) -> tuple[list[str], dict]:
    u = make_url(url)
    args = ["-h", u.host or "localhost", "-p", str(u.port or 5432), "-U", u.username]
    return args, {**os.environ, "PGPASSWORD": u.password or ""}


@pytest.mark.skipif(not (shutil.which("pg_dump") and shutil.which("pg_restore")), reason="pg_dump/pg_restore not installed")
def test_backup_and_restore_round_trip(migrated, tmp_path):
    with Session(migrated.engine) as s:
        org_id, agent_id = make_org_with_agent(s, "backup-me")
        s.commit()
    dump = tmp_path / "db.dump"
    args, env = _pg_env(migrated.url)
    subprocess.run(["pg_dump", *args, "-Fc", "-f", str(dump), migrated.name], check=True, env=env, timeout=120)
    assert dump.stat().st_size > 0

    target = TempDb()
    try:
        subprocess.run(["pg_restore", *args, "-d", target.name, "--no-owner", str(dump)], check=True, env=env, timeout=120)
        with target.engine.connect() as c:
            assert c.execute(text("select name from agents where id=:i"), {"i": agent_id}).scalar() == "backup-me-agent"
            assert c.execute(text("select version_num from alembic_version")).scalar() == "0003"
        assert alembic(target.url, "check", check=False).returncode == 0  # restored schema still matches the models
    finally:
        target.drop()


@pytest.mark.skipif(not os.environ.get("PG_RESTART_CMD"), reason="set PG_RESTART_CMD to a shell command that restarts the PostgreSQL server")
def test_data_survives_database_restart(migrated):
    with Session(migrated.engine) as s:
        _, agent_id = make_org_with_agent(s, "durable")
        s.commit()
    migrated.engine.dispose()
    subprocess.run(os.environ["PG_RESTART_CMD"], shell=True, check=True, timeout=120)
    for _ in range(30):
        try:
            with migrated.engine.connect() as c:
                assert c.execute(text("select count(*) from agents where id=:i"), {"i": agent_id}).scalar() == 1
            return
        except Exception:
            import time
            time.sleep(1)
    pytest.fail("database did not come back after restart")
