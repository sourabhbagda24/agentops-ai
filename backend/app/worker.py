"""Celery worker: executes workflows, recovers interrupted runs, ticks schedules and applies retention.
Start:  celery -A app.worker worker -l info -Q agentops,agentops_dlq     Beat:  celery -A app.worker beat -l info"""
from celery import Celery
from celery.signals import task_failure

from .config import get_settings

settings = get_settings()
celery_app = Celery("agentops", broker=settings.redis_url or "memory://", backend=settings.redis_url or "cache+memory://")
celery_app.conf.update(
    task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1, task_time_limit=settings.celery_task_time_limit,
    task_default_queue="agentops", task_serializer="json", result_serializer="json", accept_content=["json"], broker_connection_retry_on_startup=True,
    task_routes={"app.worker.dead_letter": {"queue": "agentops_dlq"}},
    beat_schedule={
        "recover-interrupted": {"task": "app.worker.recover", "schedule": 60.0},
        "tick-schedules": {"task": "app.worker.tick", "schedule": 30.0},
        "apply-retention": {"task": "app.worker.retention", "schedule": 3600.0},
    },
)


@celery_app.task(name="app.worker.run_execution", bind=True, max_retries=2, acks_late=True)
def run_execution_task(self, execution_id: str) -> str:
    from .orchestration.engine import run_execution

    return run_execution(execution_id)


@celery_app.task(name="app.worker.recover")
def recover() -> list[str]:
    from .orchestration.service import recover_interrupted

    return recover_interrupted()


@celery_app.task(name="app.worker.tick")
def tick() -> int:
    from .governance.scheduling import tick_schedules

    return tick_schedules()


@celery_app.task(name="app.worker.retention")
def retention() -> dict:
    from .governance.compliance import apply_retention_all

    return apply_retention_all()


@celery_app.task(name="app.worker.dead_letter")
def dead_letter(task_name: str, args: list, error: str) -> None:  # consumed by an operator / monitoring queue
    return None


@task_failure.connect
def _route_to_dlq(sender=None, task_id=None, exception=None, args=None, **_):
    if sender is not None and sender.name == "app.worker.run_execution":
        dead_letter.apply_async(args=[sender.name, list(args or []), str(exception)[:500]], queue="agentops_dlq")
