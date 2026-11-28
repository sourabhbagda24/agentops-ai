import threading
import time

import pytest
from app.db_retry import is_retryable, run_with_retry
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import Session

from .conftest import make_org_with_agent


@pytest.fixture()
def counters(migrated):
    with migrated.engine.begin() as c:
        c.execute(text("create table t_counter (k text primary key, v int not null)"))
        c.execute(text("insert into t_counter values ('a', 0), ('b', 0)"))
    return migrated


def test_rollback_discards_all_writes_in_the_transaction(migrated):
    with Session(migrated.engine) as s:
        make_org_with_agent(s, "gone")
        s.rollback()
    with migrated.engine.connect() as c:
        assert c.execute(text("select count(*) from organizations")).scalar() == 0


def test_failed_statement_aborts_transaction_and_session_recovers(migrated):
    with Session(migrated.engine) as s:
        make_org_with_agent(s, "ok")
        with pytest.raises(DBAPIError):
            s.execute(text("insert into agents (id) values ('only-id')"))
        s.rollback()
        assert s.execute(text("select count(*) from organizations")).scalar() == 0
        make_org_with_agent(s, "after")
        s.commit()
    with migrated.engine.connect() as c:
        assert c.execute(text("select count(*) from organizations")).scalar() == 1


def test_concurrent_updates_with_row_lock_lose_no_increments(counters):
    def work():
        for _ in range(25):
            with counters.engine.begin() as c:
                v = c.execute(text("select v from t_counter where k='a' for update")).scalar()
                c.execute(text("update t_counter set v=:v where k='a'"), {"v": v + 1})
    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    with counters.engine.connect() as c:
        assert c.execute(text("select v from t_counter where k='a'")).scalar() == 200


def test_deadlock_is_detected_and_retry_helper_recovers(counters):
    barrier = threading.Barrier(2)
    outcomes, attempts = [], {"n": 0}

    def txn(first, second, use_retry):
        def body():
            if use_retry:
                attempts["n"] += 1
            with counters.engine.begin() as c:
                c.execute(text("update t_counter set v=v+1 where k=:k"), {"k": first})
                try:
                    barrier.wait(timeout=5)
                except threading.BrokenBarrierError:
                    pass
                c.execute(text("update t_counter set v=v+1 where k=:k"), {"k": second})
        try:
            (run_with_retry(body, attempts=4, base_delay=0.01) if use_retry else body())
            outcomes.append("ok")
        except DBAPIError as exc:
            outcomes.append("deadlock" if is_retryable(exc) else f"other:{exc.orig}")

    t1 = threading.Thread(target=txn, args=("a", "b", True))
    t2 = threading.Thread(target=txn, args=("b", "a", True))
    [t.start() for t in (t1, t2)]; [t.join(30) for t in (t1, t2)]
    assert outcomes == ["ok", "ok"], outcomes  # Postgres killed one victim; the helper re-ran it
    assert attempts["n"] >= 3  # at least one transaction needed a retry
    with counters.engine.connect() as c:
        assert {r[0]: r[1] for r in c.execute(text("select k, v from t_counter"))} == {"a": 2, "b": 2}


def test_non_retryable_errors_are_not_retried(migrated):
    calls = {"n": 0}

    def bad():
        calls["n"] += 1
        with migrated.engine.begin() as c:
            c.execute(text("select * from no_such_table"))
    with pytest.raises(DBAPIError):
        run_with_retry(bad, attempts=5, base_delay=0.001)
    assert calls["n"] == 1


def test_pool_exhaustion_times_out_cleanly_and_recovers(migrated):
    eng = create_engine(migrated.url, pool_size=1, max_overflow=0, pool_timeout=1)
    held = eng.connect()
    start = time.monotonic()
    with pytest.raises(PoolTimeout):
        eng.connect()
    assert 0.9 <= time.monotonic() - start < 5
    held.close()
    with eng.connect() as c:  # the pool is healthy again after release
        assert c.execute(text("select 1")).scalar() == 1
    eng.dispose()


def test_serializable_conflict_is_flagged_retryable(counters):
    e1 = counters.engine.execution_options(isolation_level="SERIALIZABLE")
    with e1.connect() as c1, e1.connect() as c2:
        c1.execute(text("select sum(v) from t_counter")); c2.execute(text("select sum(v) from t_counter"))
        c1.execute(text("update t_counter set v=v+1 where k='a'")); c1.commit()
        with pytest.raises(DBAPIError) as ei:
            c2.execute(text("update t_counter set v=v+1 where k='a'"))
        assert is_retryable(ei.value)
