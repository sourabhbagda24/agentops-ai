from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from app.database import Base
from sqlalchemy import inspect, text

from .conftest import alembic


def diff(engine):
    with engine.connect() as conn:
        return compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)


def test_migrated_schema_has_no_drift_from_models(migrated):
    assert diff(migrated.engine) == []


def test_drift_is_detected_when_the_database_is_altered_by_hand(migrated):
    with migrated.engine.begin() as c:
        c.execute(text("alter table agents add column rogue_column text"))
        c.execute(text("create index ix_rogue on organizations (name)"))
    d = diff(migrated.engine)
    kinds = {x[0] if isinstance(x, tuple) else x[0][0] for x in d}
    assert "remove_column" in kinds and d
    assert alembic(migrated.url, "check", check=False).returncode != 0


def test_create_all_and_migrations_produce_the_same_columns(migrated, tempdb):
    from sqlalchemy import create_engine

    from tests.integration.conftest import TempDb
    other = TempDb()
    try:
        Base.metadata.create_all(other.engine)
        a, b = inspect(migrated.engine), inspect(other.engine)
        for t in Base.metadata.tables:
            assert {c["name"] for c in a.get_columns(t)} == {c["name"] for c in b.get_columns(t)}, t
    finally:
        other.drop()
    assert create_engine
