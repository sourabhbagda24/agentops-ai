"""Execution leases: exclusive claim, expiry, renewal, loss detection, and interaction with run_execution / recovery."""
import threading
import time
from datetime import timedelta

import pytest
from app.database import db_lock, session_scope
from app.models import Workflow, WorkflowExecution, now_utc, utc
from app.orchestration import engine, lease, service
from app.orchestration.engine import WorkerCrash, run_execution


def new_execution(org, faults=None) -> tuple[str, str]:
    org_id = org.get("/api/v1/auth/me").json()["organization"]["id"]
    with session_scope(org_id) as db:
        wf = db.get(Workflow, org.workflow_id())
        ex = service.create_execution(db, org_id=org_id, user_id=None, workflow=wf, input_text="Compare Northwind Analytics and Contoso Insights pricing.", state_extras={"faults": faults or {}})
        return org_id, ex.id


def lease_of(execution_id):
    with session_scope(bypass_rls=True) as db:
        e = db.get(WorkflowExecution, execution_id)
        return e.lease_owner, (utc(e.lease_expires_at) if e.lease_expires_at else None), e.status


def try_claim(execution_id, owner, ttl=30):
    with db_lock, session_scope(bypass_rls=True) as db:
        return lease.claim(db, execution_id, owner, ttl)


def test_claim_is_exclusive_renewable_and_expires(org):
    _, ex = new_execution(org)
    assert try_claim(ex, "A") and not try_claim(ex, "B")
    assert try_claim(ex, "A")  # the owner may re-claim
    with session_scope(bypass_rls=True) as db:
        assert lease.renew(db, ex, "A", 30) and not lease.renew(db, ex, "B", 30)  # only the owner can renew
        lease.release(db, ex, "B")  # a non-owner cannot release
    assert lease_of(ex)[0] == "A"
    with session_scope(bypass_rls=True) as db:
        lease.release(db, ex, "A", expire_now=True)  # what a dead worker's lease looks like after its TTL
    assert try_claim(ex, "B")
    with session_scope(bypass_rls=True) as db:
        lease.release(db, ex, "B")
    assert lease_of(ex)[:2] == (None, None) and try_claim(ex, "C")


def test_finished_executions_cannot_be_claimed(org):
    run = org.run()
    assert run["status"] == "succeeded" and not try_claim(run["id"], "A")


def test_racing_claims_have_exactly_one_winner(org):
    _, ex = new_execution(org)
    barrier, results = threading.Barrier(8), []

    def attempt(i):
        barrier.wait()
        results.append(try_claim(ex, f"w{i}"))

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(True) == 1


def test_run_execution_does_not_start_a_second_copy_while_another_worker_holds_the_lease(org):
    org_id, ex = new_execution(org)
    assert try_claim(ex, "other-worker", ttl=300)
    assert run_execution(ex) == "queued"  # skipped: nothing ran
    with session_scope(org_id) as db:
        e = db.get(WorkflowExecution, ex)
        assert e.started_at is None and e.attempt == 1 and not e.events
    with session_scope(bypass_rls=True) as db:
        lease.release(db, ex, "other-worker", expire_now=True)
    assert run_execution(ex) == "succeeded"  # lease expired: this worker takes over and finishes
    assert lease_of(ex)[:2] == (None, None)  # and gives the lease back


def test_crashed_worker_lease_lets_recovery_resume_but_a_live_lease_blocks_it(org):
    _, ex = new_execution(org, faults={"crash_at_step": "analyst"})
    with pytest.raises(WorkerCrash):
        run_execution(ex)
    owner, expires, status = lease_of(ex)
    assert status == "running" and owner and expires < now_utc()  # crash: lease is expired, not released
    with session_scope(bypass_rls=True) as db:  # simulate a healthy worker on another machine that has just taken it over
        db.get(WorkflowExecution, ex).lease_owner, db.get(WorkflowExecution, ex).lease_expires_at = "machine-2", now_utc() + timedelta(seconds=60)
    assert ex not in service.recover_interrupted(stale_after_seconds=0)
    with session_scope(bypass_rls=True) as db:
        db.get(WorkflowExecution, ex).lease_expires_at = now_utc() - timedelta(seconds=1)  # machine-2 died too
    assert ex in service.recover_interrupted(stale_after_seconds=0)


def test_renewer_keeps_the_lease_alive_and_detects_loss(org):
    _, ex = new_execution(org)
    assert try_claim(ex, "A", ttl=0.9)
    r = lease.Renewer(ex, "A", 0.9)
    r.start()
    try:
        time.sleep(1.6)  # longer than the TTL: only renewal can have kept it
        assert lease_of(ex)[1] > now_utc() and not lease.is_lost(ex)
        with session_scope(bypass_rls=True) as db:
            db.get(WorkflowExecution, ex).lease_owner = "thief"  # another worker took over
        deadline = time.time() + 3
        while not lease.is_lost(ex) and time.time() < deadline:
            time.sleep(0.1)
        assert lease.is_lost(ex)
    finally:
        r.stop()
    ctx = engine.build_ctx(ex)
    with pytest.raises(lease.LeaseLost):
        engine._flags(ctx)  # the step loop stops at its next boundary
    lease.forget(ex)
    assert not lease.is_lost(ex)