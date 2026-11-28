"""Execution leases: at most one worker runs an execution at a time, across processes and machines.

A worker claims an execution with ONE atomic conditional UPDATE (compare-and-set), so two instances racing for the same stale
execution cannot both win: PostgreSQL makes the second UPDATE wait for the first to commit and then re-evaluate the WHERE clause.
The owner renews the lease from a small background thread while it works (a single slow LLM call must not cost it the lease). If a
worker dies the lease simply expires and recovery hands the execution to someone else; a worker that finds it no longer owns the
lease stops at the next step boundary and leaves the execution alone.
"""
import os
import threading
import uuid
from datetime import timedelta

from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from ..database import db_lock, session_scope
from ..logging_setup import get_logger
from ..models import WorkflowExecution, now_utc

log = get_logger("lease")
TERMINAL = ("succeeded", "failed", "cancelled", "rejected")


class LeaseLost(Exception):
    """Another worker owns the execution now: stop without touching it."""


def new_owner() -> str:
    return f"{os.getpid()}-{uuid.uuid4().hex[:10]}"


def claim(db: Session, execution_id: str, owner: str, ttl_seconds: float) -> bool:
    now = now_utc()
    res = db.execute(
        update(WorkflowExecution)
        .where(WorkflowExecution.id == execution_id, WorkflowExecution.status.not_in(TERMINAL),
               or_(WorkflowExecution.lease_owner.is_(None), WorkflowExecution.lease_expires_at.is_(None), WorkflowExecution.lease_expires_at < now, WorkflowExecution.lease_owner == owner))
        .values(lease_owner=owner, lease_expires_at=now + timedelta(seconds=ttl_seconds)).execution_options(synchronize_session=False))
    return res.rowcount == 1


def renew(db: Session, execution_id: str, owner: str, ttl_seconds: float) -> bool:
    now = now_utc()
    res = db.execute(update(WorkflowExecution).where(WorkflowExecution.id == execution_id, WorkflowExecution.lease_owner == owner)
                     .values(lease_expires_at=now + timedelta(seconds=ttl_seconds), heartbeat_at=now).execution_options(synchronize_session=False))
    return res.rowcount == 1


def release(db: Session, execution_id: str, owner: str, expire_now: bool = False) -> None:
    """Give the lease back. `expire_now` keeps the owner but makes the lease already expired (what a dead worker's lease looks like after its TTL)."""
    values = {"lease_expires_at": now_utc() - timedelta(seconds=1)} if expire_now else {"lease_owner": None, "lease_expires_at": None}
    db.execute(update(WorkflowExecution).where(WorkflowExecution.id == execution_id, WorkflowExecution.lease_owner == owner).values(**values).execution_options(synchronize_session=False))


_lost: set[str] = set()
_lost_lock = threading.Lock()


def is_lost(execution_id: str) -> bool:
    with _lost_lock:
        return execution_id in _lost


def forget(execution_id: str) -> None:
    with _lost_lock:
        _lost.discard(execution_id)


class Renewer(threading.Thread):
    def __init__(self, execution_id: str, owner: str, ttl_seconds: float) -> None:
        super().__init__(name=f"lease-{execution_id[:8]}", daemon=True)
        self.execution_id, self.owner, self.ttl = execution_id, owner, ttl_seconds
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.wait(max(0.2, self.ttl / 3)):
            try:
                with db_lock, session_scope(bypass_rls=True) as db:
                    ok = renew(db, self.execution_id, self.owner, self.ttl)
            except Exception as exc:  # noqa: BLE001 - a transient DB error: try again before the TTL runs out
                log.warning(f"lease renewal failed: {type(exc).__name__}", extra={"execution_id": self.execution_id})
                continue
            if not ok:
                log.warning("lease lost to another worker", extra={"execution_id": self.execution_id})
                with _lost_lock:
                    _lost.add(self.execution_id)
                return

    def stop(self) -> None:
        self._halt.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=3)