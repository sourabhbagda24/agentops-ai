"""Benchmarking, simulation, chaos, drift, diagnosis/remediation, BI, graph, marketplace, documents."""
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..intelligence import benchmark, bi, chaos, diagnosis, drift, graph, marketplace, multimodal, simulation
from ..models import User, Workflow
from ..models_platform import AgentTemplate, BenchmarkRun, ChaosRun, DeadLetter, Document, DocumentChunk, DriftReport, RemediationRecord, SimulationRun
from ..orchestration import service
from ..security import get_current_user, require
from ..tools import embeddings, retrieval
from .deps import get_or_404
from .evaluation_api import _bg

router = APIRouter(prefix="/api/v1", tags=["intelligence"])


def _own_workflow(db: Session, org_id: str, workflow_id: str) -> Workflow:
    return get_or_404(db, Workflow, workflow_id, org_id, "workflow")


# ------------------------------------------------------------------ benchmark
class BenchmarkIn(BaseModel):
    name: str
    workflow_id: str
    total_tasks: int = Field(default=20, ge=1, le=1000)
    concurrency: int = Field(default=4, ge=1, le=64)
    dataset_id: str | None = None
    variants: list[dict] = Field(default_factory=lambda: [{"name": "default"}])
    seed: int = 11


@router.post("/benchmarks", status_code=201)
def create_benchmark(payload: BenchmarkIn, db: Session = Depends(get_db), user: User = Depends(require("benchmark.run"))) -> dict:
    _own_workflow(db, user.organization_id, payload.workflow_id)
    run = BenchmarkRun(organization_id=user.organization_id, name=payload.name, config=payload.model_dump(exclude={"name"}), created_by=user.id)
    db.add(run)
    db.commit()
    _bg(benchmark.run_benchmark, run.id, user.organization_id, user.id)
    db.expire_all()
    r = db.get(BenchmarkRun, run.id)
    return {"id": r.id, "name": r.name, "status": r.status, "results": r.results}


@router.get("/benchmarks")
def list_benchmarks(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": r.id, "name": r.name, "status": r.status, "config": r.config, "results": r.results, "created_at": r.created_at}
            for r in db.scalars(select(BenchmarkRun).where(BenchmarkRun.organization_id == user.organization_id).order_by(BenchmarkRun.created_at.desc()).limit(50))]


@router.get("/benchmarks/{run_id}")
def get_benchmark(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    r = get_or_404(db, BenchmarkRun, run_id, user.organization_id, "benchmark")
    return {"id": r.id, "name": r.name, "status": r.status, "config": r.config, "results": r.results}


# ------------------------------------------------------------------ simulation
class SimulationIn(BaseModel):
    name: str
    workflow_id: str
    scenarios: list[str] = Field(default_factory=lambda: list(simulation.SCENARIOS))
    tasks_per_scenario: int = Field(default=5, ge=1, le=200)
    concurrency: int = Field(default=4, ge=1, le=8)
    seed: int = 7


@router.post("/simulations", status_code=201)
def create_simulation(payload: SimulationIn, db: Session = Depends(get_db), user: User = Depends(require("simulation.run"))) -> dict:
    _own_workflow(db, user.organization_id, payload.workflow_id)
    run = SimulationRun(organization_id=user.organization_id, name=payload.name, config=payload.model_dump(exclude={"name"}), created_by=user.id)
    db.add(run)
    db.commit()
    _bg(simulation.run_simulation, run.id, user.organization_id, user.id)
    db.expire_all()
    r = db.get(SimulationRun, run.id)
    return {"id": r.id, "status": r.status, "synthetic": True, "results": r.results}


@router.get("/simulations")
def list_simulations(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": r.id, "name": r.name, "status": r.status, "synthetic": r.synthetic, "results": r.results, "created_at": r.created_at}
            for r in db.scalars(select(SimulationRun).where(SimulationRun.organization_id == user.organization_id).order_by(SimulationRun.created_at.desc()).limit(50))]


# ------------------------------------------------------------------ chaos
class ChaosIn(BaseModel):
    scenario: str
    permanent: bool = False


@router.get("/chaos/scenarios")
def chaos_scenarios(user: User = Depends(get_current_user)) -> dict:
    s = get_settings()
    return {"scenarios": list(chaos.SCENARIOS), "allowed_in_this_environment": not s.is_production and (s.allow_chaos or s.app_env in ("test", "development", "staging")), "environment": s.app_env}


@router.post("/chaos/runs", status_code=201)
def run_chaos(payload: ChaosIn, db: Session = Depends(get_db), user: User = Depends(require("chaos.run"))) -> dict:
    try:
        chaos.assert_chaos_allowed()
        result = chaos.run_scenario(user.organization_id, user.id, payload.scenario, payload.permanent)
    except chaos.ChaosNotAllowed as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    row = ChaosRun(organization_id=user.organization_id, scenario=payload.scenario, environment=get_settings().app_env, config=payload.model_dump(), status="completed", results=result, created_by=user.id)
    db.add(row)
    db.commit()
    return {"id": row.id, **result}


@router.get("/chaos/runs")
def list_chaos(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": r.id, "scenario": r.scenario, "environment": r.environment, "results": r.results, "created_at": r.created_at}
            for r in db.scalars(select(ChaosRun).where(ChaosRun.organization_id == user.organization_id).order_by(ChaosRun.created_at.desc()).limit(50))]


# ------------------------------------------------------------------ drift
@router.post("/drift/analyze")
def analyze_drift(window_days: int = 7, db: Session = Depends(get_db), user: User = Depends(require("benchmark.run"))) -> dict:
    return drift.analyze(db, user.organization_id, window_days)


@router.get("/drift/reports")
def drift_reports(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": r.id, "severity": r.severity, "findings": r.findings, "baseline_window": r.baseline_window, "current_window": r.current_window, "created_at": r.created_at}
            for r in db.scalars(select(DriftReport).where(DriftReport.organization_id == user.organization_id).order_by(DriftReport.created_at.desc()).limit(30))]


# ------------------------------------------------------------------ diagnosis, replay, remediation
@router.get("/executions/{execution_id}/diagnosis")
def get_diagnosis(execution_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return diagnosis.diagnose(db, user.organization_id, execution_id)


@router.get("/executions/{execution_id}/compare-success")
def compare_success(execution_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return diagnosis.compare_with_success(db, user.organization_id, execution_id)


class RemediateIn(BaseModel):
    action: str = Field(pattern="^(retry|retry_fallback)$")


@router.post("/executions/{execution_id}/remediate")
def remediate(execution_id: str, payload: RemediateIn, db: Session = Depends(get_db), user: User = Depends(require("remediation.run"))) -> dict:
    try:
        return diagnosis.remediate(db, user.organization_id, user.id, execution_id, payload.action)
    except service.ServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/remediations")
def list_remediations(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": r.id, "execution_id": r.execution_id, "failure_class": r.failure_class, "root_cause": r.root_cause, "action_taken": r.action_taken, "outcome": r.outcome, "attempt": r.attempt, "created_at": r.created_at}
            for r in db.scalars(select(RemediationRecord).where(RemediationRecord.organization_id == user.organization_id).order_by(RemediationRecord.created_at.desc()).limit(100))]


@router.get("/dead-letters")
def dead_letters(resolved: bool = False, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": d.id, "execution_id": d.execution_id, "step_key": d.step_key, "error_kind": d.error_kind, "reason": d.reason, "retry_count": d.retry_count, "created_at": d.created_at}
            for d in db.scalars(select(DeadLetter).where(DeadLetter.organization_id == user.organization_id, DeadLetter.resolved.is_(resolved)).order_by(DeadLetter.created_at.desc()).limit(100))]


# ------------------------------------------------------------------ BI
@router.get("/analytics/roi")
def roi(manual_minutes_per_task: float, hourly_rate: float, review_minutes_per_task: float = 0.0, days: int = 30, workflow_id: str | None = None,
        db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return bi.roi(db, user.organization_id, manual_minutes_per_task, hourly_rate, review_minutes_per_task, days, workflow_id)


@router.get("/analytics/sla")
def sla(days: int = 30, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return bi.sla(db, user.organization_id, days)


@router.get("/analytics/capacity")
def capacity(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return bi.capacity(db, user.organization_id)


# ------------------------------------------------------------------ knowledge graph
@router.get("/graph")
def get_graph(recent_executions: int = 20, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return graph.build(db, user.organization_id, recent_executions)


@router.post("/graph/sync")
def sync_graph(db: Session = Depends(get_db), user: User = Depends(require("governance.write"))) -> dict:
    return graph.sync_to_neo4j(graph.build(db, user.organization_id))


# ------------------------------------------------------------------ marketplace
class PublishIn(BaseModel):
    slug: str = Field(pattern="^[a-z0-9-]{2,60}$")
    spec: dict
    description: str = ""
    category: str = "general"
    visibility: str = Field(default="org", pattern="^(private|org|public)$")
    changelog: str = ""


def _tpl(db: Session, t: AgentTemplate) -> dict:
    return {"id": t.id, "slug": t.slug, "name": t.name, "description": t.description, "category": t.category, "visibility": t.visibility, "status": t.status, "version": t.current_version,
            "builtin": t.builtin, "imports": t.imports}


@router.get("/marketplace")
def list_templates(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    stmt = select(AgentTemplate).where(or_(AgentTemplate.organization_id == user.organization_id, AgentTemplate.organization_id.is_(None), AgentTemplate.visibility == "public")).order_by(AgentTemplate.name)
    return [_tpl(db, t) for t in db.scalars(stmt) if t.organization_id in (None, user.organization_id) or t.status == "approved"]


@router.post("/marketplace/publish", status_code=201)
def publish_template(payload: PublishIn, db: Session = Depends(get_db), user: User = Depends(require("template.publish"))) -> dict:
    try:
        t = marketplace.publish(db, user.organization_id, user.id, payload.slug, payload.spec, payload.description, payload.category, payload.visibility, payload.changelog)
    except marketplace.TemplateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _tpl(db, t)


class ReviewTemplateIn(BaseModel):
    approve: bool


@router.post("/marketplace/{template_id}/review")
def review_template(template_id: str, payload: ReviewTemplateIn, db: Session = Depends(get_db), user: User = Depends(require("template.approve"))) -> dict:
    t = db.get(AgentTemplate, template_id)
    if not t or t.organization_id != user.organization_id:
        raise HTTPException(status_code=404, detail="template not found")
    t.status = "approved" if payload.approve else "rejected"
    db.commit()
    return _tpl(db, t)


class ImportTemplateIn(BaseModel):
    name: str | None = None


@router.post("/marketplace/{template_id}/import", status_code=201)
def import_template(template_id: str, payload: ImportTemplateIn, db: Session = Depends(get_db), user: User = Depends(require("agent.write"))) -> dict:
    try:
        agent = marketplace.import_template(db, user.organization_id, user.id, template_id, user.role, payload.name)
    except marketplace.TemplateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"agent_id": agent.id, "name": agent.name, "role": agent.role}


@router.get("/marketplace/{template_id}/performance")
def template_performance(template_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return marketplace.performance(db, template_id)


# ------------------------------------------------------------------ documents (multimodal ingestion + retrieval)
@router.post("/documents", status_code=201)
async def upload_document(file: UploadFile = File(...), sensitivity: str = Form("internal"), transcript: str | None = Form(None), db: Session = Depends(get_db),
                          user: User = Depends(require("document.write"))) -> dict:
    if sensitivity not in ("public", "internal", "confidential"):
        raise HTTPException(status_code=422, detail="sensitivity must be public, internal or confidential")
    data = await file.read()
    try:
        processed = multimodal.process(file.filename or "upload", file.content_type or "application/octet-stream", data, transcript)
    except multimodal.UnsupportedMedia as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc
    doc = Document(organization_id=user.organization_id, filename=file.filename or "upload", media_type=file.content_type or "", kind=processed["kind"], size_bytes=len(data), text=processed["text"],
                   meta=processed["meta"], sensitivity=sensitivity, uploaded_by=user.id)
    db.add(doc)
    db.flush()
    chunks = retrieval.chunk_text(processed["text"], 120, 20, title=doc.filename)
    vectors, model_id = embeddings.try_embed(chunks)
    for i, c in enumerate(chunks):
        db.add(DocumentChunk(organization_id=user.organization_id, document_id=doc.id, position=i, text=c, meta={"filename": doc.filename},
                             embedding=vectors[i] if vectors else None, embedding_model=model_id if vectors else None))
    doc.chunk_count = len(chunks)
    db.commit()
    return {"id": doc.id, "filename": doc.filename, "kind": doc.kind, "chunks": doc.chunk_count, "meta": doc.meta, "sensitivity": doc.sensitivity}


@router.get("/documents")
def list_documents(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{"id": d.id, "filename": d.filename, "kind": d.kind, "size_bytes": d.size_bytes, "chunks": d.chunk_count, "sensitivity": d.sensitivity, "meta": d.meta, "created_at": d.created_at}
            for d in db.scalars(select(Document).where(Document.organization_id == user.organization_id).order_by(Document.created_at.desc()).limit(200))]


@router.get("/documents/search")
def search_documents(q: str, top_k: int = 5, rewrite: bool | None = None, reranker: str | None = None, db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)) -> dict:
    """`rewrite` and `reranker` ('none'|'heuristic'|'llm') override the server defaults for this one search (used by RAG Eval to compare settings)."""
    from ..tools.builtin import ToolContext, document_search

    if reranker is not None and reranker not in ("none", "heuristic", "llm"):
        raise HTTPException(status_code=422, detail="reranker must be none, heuristic or llm")
    args: dict = {"query": q, "top_k": top_k}
    if rewrite is not None:
        args["rewrite"] = rewrite
    if reranker is not None:
        args["reranker"] = reranker
    return document_search(ToolContext(user.organization_id, allow_confidential=False), args)


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: str, db: Session = Depends(get_db), user: User = Depends(require("document.write"))) -> None:
    doc = get_or_404(db, Document, document_id, user.organization_id, "document")
    for c in db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == doc.id)):
        db.delete(c)
    db.delete(doc)
    db.commit()