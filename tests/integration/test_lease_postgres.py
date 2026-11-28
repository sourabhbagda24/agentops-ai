"""Execution leases under REAL concurrency: separate PostgreSQL connections racing for the same execution."""
import threading
import time
from datetime import timedelta

from app.models import Workflow, WorkflowExecution, now_utc
from app.orchestration import lease
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from .conftest import make_org_with_agent


def make_execution(engine, status="queued") -> str:
    with Session(engine) as s:
        org_id, _ = make_org_with_agent(s, f"o{time.time_ns()}")
        wf = Workflow(organization_id=org_id, name="wf")
        s.add(wf)
        s.flush()
        ex = WorkflowExecution(workflow_id=wf.id, organization_id=org_id, trace_id=f"t-{time.time_ns()}", status=status, mode="live", input_text="hello world")
        s.add(ex)
        s.commit()
        return ex.id


def race(url, execution_id, workers=16) -> list[bool]:
    engine = create_engine(url, pool_size=workers, max_overflow=0)
    barrier, out = threading.Barrier(workers), []

    def attempt(i):
        with Session(engine) as s:
            barrier.wait()
            ok = lease.claim(s, execution_id, f"worker-{i}", 30)
            s.commit()
            out.append(ok)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(workers)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    engine.dispose()
    return out


def test_sixteen_connections_racing_give_exactly_one_winner_every_time(migrated):
    for _ in range(15):
        results = race(migrated.url, make_execution(migrated.engine))
        assert len(results) == 16 and results.count(True) == 1


def test_an_expired_lease_is_taken_over_by_exactly_one_worker(migrated):
    ex = make_execution(migrated.engine)
    with Session(migrated.engine) as s:
        assert lease.claim(s, ex, "dead-worker", 30)
        s.commit()
    assert race(migrated.url, ex).count(True) == 0  # still live: nobody can take it
    with Session(migrated.engine) as s:
        s.get(WorkflowExecution, ex).lease_expires_at = now_utc() - timedelta(seconds=5)
        s.commit()
    assert race(migrated.url, ex).count(True) == 1


def test_a_second_claim_waits_for_the_first_to_commit_then_loses(migrated):
    ex = make_execution(migrated.engine)
    a_claimed, outcome = threading.Event(), {}

    def first():
        with Session(migrated.engine) as s:
            assert lease.claim(s, ex, "A", 30)
            a_claimed.set()
            time.sleep(0.8)  # holds the row lock with the claim uncommitted
            s.commit()

    def second():
        a_claimed.wait()
        t0 = time.time()
        with Session(migrated.engine) as s:
            outcome["won"] = lease.claim(s, ex, "B", 30)
            s.commit()
        outcome["waited"] = time.time() - t0

    ts = [threading.Thread(target=first), threading.Thread(target=second)]
    [t.start() for t in ts]
    [t.join(20) for t in ts]
    assert outcome["won"] is False and outcome["waited"] >= 0.5  # blocked on the row lock, then re-checked the WHERE clause against the committed row
    with migrated.engine.connect() as c:
        assert c.execute(text("select lease_owner from workflow_executions where id=:i"), {"i": ex}).scalar() == "A"