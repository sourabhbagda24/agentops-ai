"""Recurring workflow schedules (cron via croniter or fixed interval)."""
from datetime import UTC, datetime, timedelta

from croniter import croniter
from sqlalchemy import select

from ..database import db_lock, session_scope
from ..models import Workflow, now_utc, utc
from ..models_platform import Schedule
from ..orchestration import service


def next_run(cron: str | None, interval_minutes: int | None, after: datetime | None = None) -> datetime:
    base = after or datetime.now(UTC)
    if cron:
        if not croniter.is_valid(cron):
            raise ValueError("invalid cron expression")
        return croniter(cron, base).get_next(datetime).astimezone(UTC)
    if interval_minutes and interval_minutes >= 1:
        return base + timedelta(minutes=interval_minutes)
    raise ValueError("provide a cron expression or interval_minutes >= 1")


def tick_schedules(now: datetime | None = None) -> int:
    now = now or now_utc()
    fired = 0
    with session_scope(bypass_rls=True) as db:
        due = [(s.id, s.organization_id) for s in db.scalars(select(Schedule).where(Schedule.enabled.is_(True))) if s.next_run_at and utc(s.next_run_at) <= now]
    for sid, org in due:
        with db_lock, session_scope(org) as db:
            s = db.get(Schedule, sid)
            wf = db.get(Workflow, s.workflow_id)
            try:
                ex = service.create_execution(db, org_id=org, user_id=None, workflow=wf, input_text=s.input_text, idempotency_key=f"sched:{sid}:{utc(s.next_run_at).isoformat()}")
            except service.ServiceError:
                s.next_run_at = next_run(s.cron, s.interval_minutes, now)
                continue
            s.last_run_at, s.last_execution_id = now, ex.id
            s.next_run_at = next_run(s.cron, s.interval_minutes, now)
            exec_id = ex.id
        service.dispatch(exec_id)
        fired += 1
    return fired
