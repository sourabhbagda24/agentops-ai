import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from . import models, models_platform  # noqa: F401  (register tables)
from .api.evaluation_api import router as evaluation_router
from .api.governance_api import router as governance_router
from .api.intelligence_api import router as intelligence_router
from .api.loadtest_api import router as loadtest_router
from .api.ops_api import router as ops_router
from .api.platform_api import router as platform_router
from .api.cost_report_api import router as cost_report_router
from . import alert_email  # noqa: F401  (registers the alert e-mail hooks)
from .api.doc_profile_api import router as doc_profile_router
from .api.email_api import router as email_router
from .api.rag_chat_api import router as rag_chat_router
from .api.rag_eval_api import router as rag_eval_router
from .api.rag_tune_api import router as rag_tune_router
from .api.traces_api import router as traces_router
from .config import get_settings
from .database import Base, db_ping, engine, session_scope
from .logging_setup import configure_logging, correlation_id, get_logger
from .observability import metrics
from .observability.otel import configure_otel, shutdown_otel
from .orchestration.service import ServiceError
from .reliability.ratelimit import get_limiter
from .routers_agents import router as agents_router
from .routers_auth import admin_router
from .routers_auth import router as auth_router
from .routers_workflows import router as workflows_router

log = get_logger("main")
settings = get_settings()


async def _recovery_loop() -> None:
    """Thread mode has no Celery beat, so this process resumes executions left 'running' by a restart/redeploy."""
    from .orchestration.service import recover_interrupted
    while True:
        try:
            await asyncio.to_thread(recover_interrupted)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never let the loop die
            log.exception("recovery loop failed")
        await asyncio.sleep(max(5, settings.recovery_interval_seconds))


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.validate_for_runtime()
    configure_logging()
    configure_otel()
    if settings.auto_create_tables:
        Base.metadata.create_all(bind=engine)
    from .intelligence.marketplace import seed_builtin

    try:
        with session_scope(bypass_rls=True) as db:
            seed_builtin(db)
    except Exception:  # noqa: BLE001 - tables may not exist yet when migrations have not been applied
        log.warning("built-in template seeding skipped (run `alembic upgrade head`)")
    log.info("agentops started", extra={"env": settings.app_env, "execution_mode": settings.execution_mode})
    recovery_task = asyncio.create_task(_recovery_loop()) if settings.execution_mode == "thread" else None
    yield
    if recovery_task:
        recovery_task.cancel()
    shutdown_otel()  # graceful shutdown: flush telemetry
    engine.dispose()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan,
              description="Agent lifecycle platform: orchestration, evaluation, observability, routing, cost, security and governance.")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], allow_headers=["Authorization", "Content-Type", "X-API-Key", "Idempotency-Key", "X-Request-ID"])


@app.middleware("http")
async def request_pipeline(request: Request, call_next):
    cid = request.headers.get("X-Request-ID") or uuid4().hex
    token = correlation_id.set(cid)
    started = time.perf_counter()
    path = request.url.path
    try:
        if path.startswith("/api/") and request.method != "OPTIONS":
            who = request.headers.get("X-API-Key") or request.headers.get("Authorization") or (request.client.host if request.client else "anon")
            result = get_limiter().hit(f"api:{hash(who)}", settings.rate_limit_per_minute)
            if not result.allowed:
                return JSONResponse(status_code=429, content={"detail": "Rate limit exceeded", "correlation_id": cid}, headers={"Retry-After": str(result.retry_after), "X-Request-ID": cid})
        response = await call_next(request)
    finally:
        correlation_id.reset(token)
    elapsed = time.perf_counter() - started
    if path.startswith("/api/"):
        metrics.HTTP_REQUESTS.labels(request.method, str(response.status_code)).inc()
        metrics.HTTP_LATENCY.observe(elapsed)
    response.headers.update({"X-Request-ID": cid, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})
    return response


@app.exception_handler(ServiceError)
async def service_error_handler(request: Request, exc: ServiceError):
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc), "correlation_id": correlation_id.get()})


@app.exception_handler(PoolTimeout)
async def pool_exhausted(request: Request, exc: PoolTimeout):
    """All DB connections are busy: tell clients to retry instead of returning an opaque 500."""
    log.warning("database pool exhausted", extra={"path": request.url.path})
    return JSONResponse(status_code=503, headers={"Retry-After": "2"}, content={"detail": "Service busy: database connection pool exhausted. Retry shortly.", "correlation_id": correlation_id.get()})


@app.exception_handler(OperationalError)
async def database_unavailable(request: Request, exc: OperationalError):
    """Connection lost, server restarting, deadlock victim, SQLite lock timeout: transient by nature, so 503 + Retry-After."""
    log.warning("database operational error", extra={"path": request.url.path, "error": type(exc.orig).__name__})
    return JSONResponse(status_code=503, headers={"Retry-After": "2"}, content={"detail": "Database temporarily unavailable. Retry shortly.", "correlation_id": correlation_id.get()})


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("unhandled error", extra={"path": request.url.path})
    return JSONResponse(status_code=500, content={"detail": "Internal server error", "correlation_id": correlation_id.get()})


for r in (auth_router, admin_router, agents_router, workflows_router, platform_router, governance_router, evaluation_router, intelligence_router, ops_router, traces_router, loadtest_router, rag_eval_router, rag_tune_router, rag_chat_router, email_router, doc_profile_router, cost_report_router):
    app.include_router(r)


@app.get("/healthz", tags=["system"])
def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "agentops-api"}


@app.get("/readyz", tags=["system"])
def readyz() -> JSONResponse:
    checks = {"database": "ok" if db_ping() else "unavailable"}
    if settings.redis_url:
        try:
            import redis

            redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2).ping()
            checks["redis"] = "ok"
        except Exception:  # noqa: BLE001
            checks["redis"] = "unavailable"
    ready = all(v == "ok" for v in checks.values())
    return JSONResponse(status_code=200 if ready else 503, content={"status": "ready" if ready else "not_ready", **checks})


@app.get("/metrics", tags=["system"], include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    if settings.metrics_token and request.headers.get("Authorization") != f"Bearer {settings.metrics_token}":
        raise HTTPException(status_code=401, detail="metrics token required")
    return Response(metrics.render(), media_type="text/plain; version=0.0.4")


frontend_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if frontend_dist.exists() and (frontend_dist / "assets").exists():
    app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def frontend_index() -> FileResponse:
        return FileResponse(frontend_dist / "index.html")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend_fallback(path: str) -> FileResponse:
        if path.startswith(("api/", "docs", "openapi")):
            raise HTTPException(status_code=404)
        candidate = (frontend_dist / path).resolve()
        inside = frontend_dist.resolve() in candidate.parents
        return FileResponse(candidate if inside and candidate.is_file() else frontend_dist / "index.html")