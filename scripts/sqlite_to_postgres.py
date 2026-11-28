"""Copy all data from a SQLite AgentOps database into a PostgreSQL one (one-way, safe to re-run).

    python scripts/sqlite_to_postgres.py --sqlite agentops.db --postgres postgresql+psycopg://agentops:agentops@localhost:5432/agentops

- Creates any missing tables in PostgreSQL first.
- Copies tables parents-first, in batches. Rows that already exist (same primary key or any unique value) are skipped, so running it twice
  does not duplicate anything and the load-test organisation already in PostgreSQL is left untouched.
- Columns that exist in the model but not in an older SQLite file (e.g. lease_owner) are left to their defaults.
- The SQLite file is only read, never changed.
Run it from the project root with the virtual environment active and PYTHONPATH=backend.
"""
import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

BATCH = 500


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", required=True, help="path to the SQLite file, e.g. agentops.db")
    ap.add_argument("--postgres", required=True, help="SQLAlchemy URL of the PostgreSQL database")
    args = ap.parse_args()
    if not Path(args.sqlite).is_file():
        print(f"error: SQLite file not found: {args.sqlite}")
        return 1
    if not args.postgres.startswith("postgres"):
        print("error: --postgres must be a postgresql+psycopg:// URL")
        return 1

    from app import models, models_platform  # noqa: F401 - registers every table on Base.metadata
    from app.database import Base

    src = create_engine(f"sqlite:///{Path(args.sqlite).resolve().as_posix()}")
    dst = create_engine(args.postgres)
    Base.metadata.create_all(dst)
    have = set(inspect(src).get_table_names())
    total_copied = total_skipped = 0
    with src.connect() as sconn, dst.begin() as dconn:
        for table in Base.metadata.sorted_tables:
            if table.name not in have:
                continue
            cols = {c["name"] for c in inspect(src).get_columns(table.name)}
            use = [c for c in table.columns if c.name in cols]
            if not use:
                continue
            rows = sconn.execute(table.select().with_only_columns(*use)).mappings().all()
            before = dconn.execute(select(func.count()).select_from(table)).scalar_one()
            for i in range(0, len(rows), BATCH):
                dconn.execute(pg_insert(table).on_conflict_do_nothing(), [dict(r) for r in rows[i:i + BATCH]])
            copied = dconn.execute(select(func.count()).select_from(table)).scalar_one() - before  # executemany rowcount is unreliable
            skipped = len(rows) - copied
            total_copied += copied
            total_skipped += skipped
            if rows:
                print(f"{table.name:32s} copied {copied:6d}   skipped(existing) {skipped:6d}")
    print(f"done: {total_copied} rows copied, {total_skipped} skipped because they already existed")
    return 0


if __name__ == "__main__":
    sys.exit(main())