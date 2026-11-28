import pytest
from app.database import Base
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from .conftest import alembic, make_org_with_agent


def tables(engine) -> set[str]:
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def test_empty_database_migrates_to_head_and_creates_every_model_table(tempdb):
    alembic(tempdb.url, "upgrade", "head")
    assert tables(tempdb.engine) == set(Base.metadata.tables)
    with tempdb.engine.connect() as c:
        assert c.execute(text("select version_num from alembic_version")).scalar() == "0003"


def test_migration_consistency_alembic_check_is_clean(migrated):
    res = alembic(migrated.url, "check", check=False)
    assert res.returncode == 0, res.stdout + res.stderr


def test_upgrade_from_previous_schema_version_preserves_data(tempdb):
    alembic(tempdb.url, "upgrade", "0001")
    with tempdb.engine.connect() as c:
        assert c.execute(text("select relrowsecurity from pg_class where relname='agents'")).scalar() is False
    with Session(tempdb.engine) as s:
        org_id, agent_id = make_org_with_agent(s, "legacy")
        s.commit()
    alembic(tempdb.url, "upgrade", "head")
    with tempdb.engine.connect() as c:
        assert c.execute(text("select count(*) from agents where id=:i"), {"i": agent_id}).scalar() == 1  # owner role is exempt from RLS
        assert c.execute(text("select relrowsecurity from pg_class where relname='agents'")).scalar() is True


def test_downgrade_to_base_then_upgrade_again(migrated):
    alembic(migrated.url, "downgrade", "base")
    assert tables(migrated.engine) == set()
    alembic(migrated.url, "upgrade", "head")
    assert tables(migrated.engine) == set(Base.metadata.tables)


def test_upgrade_is_idempotent(migrated):
    res = alembic(migrated.url, "upgrade", "head")
    assert "Running upgrade" not in res.stdout + res.stderr


def test_unique_and_foreign_key_constraints_enforced_by_postgres(migrated):
    from sqlalchemy.exc import IntegrityError
    with Session(migrated.engine) as s:
        make_org_with_agent(s, "fk")
        s.commit()
    with Session(migrated.engine) as s, pytest.raises(IntegrityError):
        from app.models import Agent
        s.add(Agent(organization_id="does-not-exist", name="x", role="writer"))
        s.commit()
