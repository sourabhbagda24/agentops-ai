"""Business analytics: ROI, SLA compliance and capacity.

All financial outputs are estimates and explicitly include their assumptions.
This module is compatible with Linux, macOS and Windows.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import WorkflowExecution, now_utc, utc
from ..models_platform import SLAPolicy


def _process_max_rss_mb() -> float:
    """Return current process maximum RSS in MB, cross-platform."""

    # Linux and macOS
    try:
        import resource  # type: ignore
    except ImportError:
        resource = None

    if resource is not None:
        usage = resource.getrusage(resource.RUSAGE_SELF)
        rss = float(usage.ru_maxrss)

        # Linux reports KB; macOS reports bytes.
        if sys.platform == "darwin":
            return round(rss / (1024 * 1024), 1)

        return round(rss / 1024, 1)

    # Windows
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(ProcessMemoryCounters)

            process_handle = ctypes.windll.kernel32.GetCurrentProcess()
            get_memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
            get_memory_info.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ProcessMemoryCounters),
                wintypes.DWORD,
            ]
            get_memory_info.restype = wintypes.BOOL

            success = get_memory_info(
                process_handle,
                ctypes.byref(counters),
                counters.cb,
            )

            if success:
                return round(
                    counters.PeakWorkingSetSize / (1024 * 1024),
                    1,
                )
        except (AttributeError, OSError, TypeError, ValueError):
            pass

    # Safe fallback when process memory cannot be measured.
    return 0.0


def _live(
    db: Session,
    org_id: str,
    days: int,
    workflow_id: str | None = None,
) -> list[WorkflowExecution]:
    """Return only real live executions for an organization."""

    since = now_utc() - timedelta(days=days)

    query = select(WorkflowExecution).where(
        WorkflowExecution.organization_id == org_id,
        WorkflowExecution.created_at >= since,
    )

    if workflow_id:
        query = query.where(WorkflowExecution.workflow_id == workflow_id)

    executions = list(db.scalars(query))

    return [
        execution
        for execution in executions
        if not execution.synthetic and execution.mode == "live"
    ]


def roi(
    db: Session,
    org_id: str,
    manual_minutes_per_task: float,
    hourly_rate: float,
    review_minutes_per_task: float = 0.0,
    days: int = 30,
    workflow_id: str | None = None,
) -> dict[str, Any]:
    """Calculate estimated return on investment."""

    completed = [
        execution
        for execution in _live(db, org_id, days, workflow_id)
        if execution.status == "succeeded"
    ]

    task_count = len(completed)

    automated_minutes = sum(
        (
            utc(execution.finished_at) - utc(execution.started_at)
        ).total_seconds()
        for execution in completed
        if execution.finished_at and execution.started_at
    ) / 60

    api_cost = sum(
        float(execution.actual_cost or 0.0)
        for execution in completed
    )

    saved_minutes = max(
        0.0,
        task_count * (manual_minutes_per_task - review_minutes_per_task),
    )

    labor_saved = saved_minutes / 60 * hourly_rate

    return {
        "is_estimate": True,
        "period_days": days,
        "successful_tasks": task_count,
        "inputs": {
            "manual_minutes_per_task": manual_minutes_per_task,
            "review_minutes_per_task": review_minutes_per_task,
            "hourly_rate": hourly_rate,
        },
        "automated_execution_minutes": round(automated_minutes, 3),
        "human_review_minutes": round(
            task_count * review_minutes_per_task,
            2,
        ),
        "api_cost_usd": round(api_cost, 8),
        "estimated_labor_savings": round(labor_saved, 2),
        "net_estimated_savings": round(
            labor_saved - api_cost,
            2,
        ),
        "assumptions": [
            "Manual duration and hourly rate are user-supplied assumptions, not measured.",
            "Only successful, live, non-synthetic executions count.",
            "Savings are estimates, not verified financial results.",
            "API cost excludes infrastructure and unpriced model usage.",
        ],
    }


def sla(
    db: Session,
    org_id: str,
    days: int = 30,
) -> dict[str, Any]:
    """Calculate SLA compliance for all enabled organization policies."""

    policies = list(
        db.scalars(
            select(SLAPolicy).where(
                SLAPolicy.organization_id == org_id,
                SLAPolicy.enabled.is_(True),
            )
        )
    )

    rows: list[dict[str, Any]] = []
    current_time = now_utc()

    for policy in policies:
        executions = [
            execution
            for execution in _live(
                db,
                org_id,
                days,
                policy.workflow_id,
            )
            if execution.finished_at and execution.started_at
        ]

        within_target = [
            execution
            for execution in executions
            if (
                utc(execution.finished_at)
                - utc(execution.started_at)
            ).total_seconds()
            <= policy.target_seconds
        ]

        all_policy_executions = _live(
            db,
            org_id,
            days,
            policy.workflow_id,
        )

        delayed = [
            execution.id
            for execution in all_policy_executions
            if (
                execution.status in {"running", "queued"}
                and execution.started_at
                and (
                    current_time - utc(execution.started_at)
                ).total_seconds()
                > policy.target_seconds
            )
        ]

        failed = [
            execution.id
            for execution in all_policy_executions
            if execution.status == "failed"
        ]

        compliance_percent = (
            round(
                100 * len(within_target) / len(executions),
                2,
            )
            if executions
            else None
        )

        rows.append(
            {
                "policy_id": policy.id,
                "workflow_id": policy.workflow_id,
                "target_seconds": policy.target_seconds,
                "target_percent": policy.target_percent,
                "executions": len(executions),
                "within_target": len(within_target),
                "compliance_percent": compliance_percent,
                "compliant": (
                    compliance_percent is not None
                    and compliance_percent >= policy.target_percent
                ),
                "delayed_executions": delayed,
                "failed_executions": failed,
            }
        )

    return {
        "period_days": days,
        "policies": rows,
    }


def capacity(
    db: Session,
    org_id: str,
) -> dict[str, Any]:
    """Return organization execution capacity metrics."""

    current_time = now_utc()
    one_hour_ago = current_time - timedelta(hours=1)

    recent_executions = list(
        db.scalars(
            select(WorkflowExecution).where(
                WorkflowExecution.organization_id == org_id,
                WorkflowExecution.created_at >= one_hour_ago,
            )
        )
    )

    all_queued = list(
        db.scalars(
            select(WorkflowExecution).where(
                WorkflowExecution.organization_id == org_id,
                WorkflowExecution.status == "queued",
            )
        )
    )

    running = [
        execution
        for execution in recent_executions
        if execution.status == "running"
    ]

    finished = [
        execution
        for execution in recent_executions
        if execution.finished_at
    ]

    settings = get_settings()

    worker_slots = (
        settings.thread_pool_size
        if settings.execution_mode == "thread"
        else None
    )

    queue_wait_times = [
        (
            current_time
            - utc(execution.queued_at or execution.created_at)
        ).total_seconds()
        for execution in all_queued
    ]

    oldest_queued_seconds = max(queue_wait_times, default=0.0)

    worker_utilization = (
        round(len(running) / worker_slots, 3)
        if worker_slots and worker_slots > 0
        else None
    )

    return {
        "queue_depth": len(all_queued),
        "concurrent_executions": len(running),
        "throughput_last_hour": len(finished),
        "worker_slots": worker_slots,
        "worker_utilization": worker_utilization,
        "oldest_queued_seconds": round(
            oldest_queued_seconds,
            1,
        ),
        "resource_utilization": {
            "api_process_max_rss_mb": _process_max_rss_mb(),
            "note": (
                "Process-level memory only; use Prometheus, "
                "Node Exporter or cAdvisor for host and worker utilization."
            ),
        },
    }
