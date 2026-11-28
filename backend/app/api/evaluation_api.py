"""Evaluation datasets, runs, human review, quality gates, releases, prompts, experiments."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..database import get_db
from ..evaluation import datasets, judge, metrics, regression, runner
from ..governance import versions
from ..intelligence import experiments as exp_mod
from ..models import User
from ..models_platform import EvalCaseResult, EvalRun, EvalTestCase, Experiment, PromptVersion, QualityGate, Release
from ..security import get_current_user, require
from .deps import get_or_404, ip_of

router = APIRouter(prefix="/api/v1", tags=["evaluation"])


def _bg(fn, *args) -> None:
    """Run synchronously in inline mode (deterministic, testable); in other modes use the shared executor."""
    if get_settings().execution_mode == "inline":
        fn(*args)
    else:
        from ..orchestration.service import _pool_submit

        _pool_submit(fn, *args)


# ------------------------------------------------------------------ datasets
class CaseIn(BaseModel):
    input_text: str
    reference_answer: str | None = None
    contexts: list[str] = Field(default_factory=list)
    expected_tools: list[dict] = Field(default_factory=list)
    criteria: dict = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


class DatasetIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = ""
    task_type: str = "general"
    is_regression: bool = False
    cases: list[CaseIn] = Field(default_factory=list)


def _ds(db: Session, ds, version: int | None = None) -> dict:
    _, ver = datasets.get_version(db, ds.organization_id, ds.id, version)
    cases = datasets.cases_of(db, ver.id)
    return {"id": ds.id, "name": ds.name, "description": ds.description, "task_type": ds.task_type, "is_regression": ds.is_regression, "current_version": ds.current_version,
            "version": ver.version, "case_count": len(cases),
            "cases": [{"id": c.id, "input_text": c.input_text, "reference_answer": c.reference_answer, "contexts": c.contexts, "expected_tools": c.expected_tools, "criteria": c.criteria, "tags": c.tags} for c in cases]}


@router.post("/datasets", status_code=201)
def create_dataset(payload: DatasetIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require("dataset.write"))) -> dict:
    try:
        ds = datasets.create_dataset(db, user.organization_id, payload.name, [c.model_dump() for c in payload.cases], payload.description, payload.task_type, payload.is_regression)
    except datasets.DatasetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, user, "dataset.create", "dataset", ds.id, ip=ip_of(request))
    db.commit()
    return _ds(db, ds)


@router.get("/datasets")
def list_datasets(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    from ..models_platform import EvalDataset

    out = []
    for ds in db.scalars(select(EvalDataset).where(EvalDataset.organization_id == user.organization_id).order_by(EvalDataset.created_at.desc())):
        d = _ds(db, ds)
        d.pop("cases")
        out.append(d)
    return out


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str, version: int | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    try:
        ds, _ = datasets.get_version(db, user.organization_id, dataset_id, version)
    except datasets.DatasetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _ds(db, ds, version)


class VersionIn(BaseModel):
    add: list[CaseIn] = Field(default_factory=list)
    remove_ids: list[str] = Field(default_factory=list)
    notes: str = ""


@router.post("/datasets/{dataset_id}/versions", status_code=201)
def new_dataset_version(dataset_id: str, payload: VersionIn, db: Session = Depends(get_db), user: User = Depends(require("dataset.write"))) -> dict:
    try:
        ver = datasets.new_version(db, user.organization_id, dataset_id, [c.model_dump() for c in payload.add], payload.remove_ids, payload.notes)
    except datasets.DatasetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"dataset_id": dataset_id, "version": ver.version}


class ImportIn(BaseModel):
    name: str
    format: str = "json"
    content: str
    description: str = ""


@router.post("/datasets/import", status_code=201)
def import_dataset(payload: ImportIn, db: Session = Depends(get_db), user: User = Depends(require("dataset.write"))) -> dict:
    try:
        cases = datasets.parse_import(payload.format, payload.content)
        ds = datasets.create_dataset(db, user.organization_id, payload.name, cases, payload.description)
    except (datasets.DatasetError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"id": ds.id, "cases": len(cases)}


@router.get("/datasets/{dataset_id}/export")
def export_dataset(dataset_id: str, fmt: str = "json", version: int | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> PlainTextResponse:
    try:
        body = datasets.export(db, user.organization_id, dataset_id, fmt, version)
    except datasets.DatasetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return PlainTextResponse(body, media_type="text/csv" if fmt == "csv" else "application/json")


# ------------------------------------------------------------------ runs
class RunIn(BaseModel):
    dataset_id: str
    dataset_version: int | None = None
    target_type: str = Field(pattern="^(workflow|agent|prompt)$")
    target_id: str
    target_version: int | None = None
    evaluator: str = Field(default="lexical", pattern="^(lexical|judge|both)$")
    config: dict = Field(default_factory=dict)


def _run_out(r: EvalRun) -> dict:
    return {"id": r.id, "dataset_id": r.dataset_id, "dataset_version": r.dataset_version, "target_type": r.target_type, "target_id": r.target_id, "target_version": r.target_version,
            "evaluator": r.evaluator, "status": r.status, "summary": r.summary, "gate": r.gate, "baseline_run_id": r.baseline_run_id, "created_at": r.created_at,
            "started_at": r.started_at, "finished_at": r.finished_at}


@router.post("/evaluations/runs", status_code=201)
def start_run(payload: RunIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require("eval.run"))) -> dict:
    try:
        ds, ver = datasets.get_version(db, user.organization_id, payload.dataset_id, payload.dataset_version)
    except datasets.DatasetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if payload.target_type == "workflow":
        from ..models import Workflow

        get_or_404(db, Workflow, payload.target_id, user.organization_id, "workflow")
    elif payload.target_type == "agent":
        from ..models import Agent

        get_or_404(db, Agent, payload.target_id, user.organization_id, "agent")
    run = EvalRun(organization_id=user.organization_id, dataset_id=ds.id, dataset_version=ver.version, target_type=payload.target_type, target_id=payload.target_id,
                  target_version=payload.target_version, evaluator=payload.evaluator, config=payload.config, status="pending", created_by=user.id)
    db.add(run)
    audit(db, user, "evaluation.run", "eval_run", run.id, ip=ip_of(request))
    db.commit()
    _bg(runner.execute_run, run.id, user.organization_id, user.id)
    db.expire_all()
    return _run_out(db.get(EvalRun, run.id))


@router.get("/evaluations/runs")
def list_runs(target_id: str | None = None, limit: int = 50, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    stmt = select(EvalRun).where(EvalRun.organization_id == user.organization_id).order_by(EvalRun.created_at.desc()).limit(min(limit, 200))
    if target_id:
        stmt = stmt.where(EvalRun.target_id == target_id)
    return [_run_out(r) for r in db.scalars(stmt)]


@router.get("/evaluations/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    run = get_or_404(db, EvalRun, run_id, user.organization_id, "evaluation run")
    cases = db.scalars(select(EvalCaseResult).where(EvalCaseResult.run_id == run.id).order_by(EvalCaseResult.created_at, EvalCaseResult.id))
    inputs = {c.id: c.input_text for c in db.scalars(select(EvalTestCase).where(EvalTestCase.organization_id == user.organization_id))}
    return {**_run_out(run), "cases": [{"id": c.id, "test_case_id": c.test_case_id, "input_text": inputs.get(c.test_case_id), "output_text": c.output_text, "scores": c.scores, "judge": c.judge,
                                          "passed": c.passed, "latency_ms": c.latency_ms, "tokens": c.tokens, "cost": c.cost, "error": c.error, "execution_id": c.execution_id,
                                          "human_score": c.human_score, "human_comment": c.human_comment} for c in cases]}


class ReviewIn(BaseModel):
    score: float = Field(ge=0, le=1)
    comment: str = ""


@router.post("/evaluations/runs/{run_id}/cases/{case_result_id}/review")
def human_review(run_id: str, case_result_id: str, payload: ReviewIn, db: Session = Depends(get_db), user: User = Depends(require("eval.run"))) -> dict:
    case = get_or_404(db, EvalCaseResult, case_result_id, user.organization_id, "case result")
    if case.run_id != run_id:
        raise HTTPException(status_code=404, detail="case result not found")
    case.human_score, case.human_comment = payload.score, payload.comment
    db.commit()
    return {"id": case.id, "human_score": case.human_score, "machine_overall": case.scores.get("overall"), "note": "human score is stored separately and never overwrites machine scores"}


@router.get("/evaluations/runs/{run_id}/compare/{other_id}")
def compare_runs(run_id: str, other_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    base, new = (get_or_404(db, EvalRun, i, user.organization_id, "evaluation run") for i in (run_id, other_id))
    cases = lambda r: list(db.scalars(select(EvalCaseResult).where(EvalCaseResult.run_id == r.id)))  # noqa: E731
    return regression.compare(base.summary, new.summary, cases(base), cases(new))


class MetricsIn(BaseModel):
    question: str
    answer: str
    contexts: list[str] = Field(default_factory=list)
    reference: str | None = None
    criteria: dict | None = None
    use_judge: bool = False
    rubric: dict | None = None


@router.post("/evaluations/score")
def score_text(payload: MetricsIn, user: User = Depends(get_current_user)) -> dict:
    """Ad-hoc scoring of an answer (lexical metrics and optionally the LLM judge)."""
    out = metrics.evaluate_case(question=payload.question, answer=payload.answer, contexts=payload.contexts, reference=payload.reference, criteria=payload.criteria)
    if payload.use_judge:
        out["judge"] = judge.judge(runner.judge_llm(user.organization_id), payload.question, payload.answer, payload.contexts, payload.reference, payload.rubric).as_dict()
    return out


# ------------------------------------------------------------------ gates & releases
class GateIn(BaseModel):
    name: str
    target_type: str = "*"
    target_id: str | None = None
    min_overall: float = 0.6
    max_regression: float = 0.05
    metric_mins: dict = Field(default_factory=dict)
    min_cases: int = 1


@router.get("/quality-gates")
def list_gates(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [{c.name: getattr(g, c.name) for c in QualityGate.__table__.columns} for g in db.scalars(select(QualityGate).where(QualityGate.organization_id == user.organization_id))]


@router.post("/quality-gates", status_code=201)
def create_gate(payload: GateIn, db: Session = Depends(get_db), user: User = Depends(require("policy.write"))) -> dict:
    g = QualityGate(organization_id=user.organization_id, **payload.model_dump())
    db.add(g)
    db.commit()
    return {"id": g.id}


class PromoteIn(BaseModel):
    target_type: str = Field(pattern="^(agent|prompt)$")
    target_id: str
    version: int
    stage: str = Field(pattern="^(canary|production)$")
    canary_percent: int = Field(default=0, ge=0, le=100)
    note: str = ""


@router.post("/releases/promote", status_code=201)
def promote(payload: PromoteIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require("release.promote"))) -> dict:
    try:
        rel = versions.promote(db, user.organization_id, user.id, payload.target_type, payload.target_id, payload.version, payload.stage, payload.canary_percent, payload.note)
    except versions.PromotionBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit(db, user, "release.promote", payload.target_type, payload.target_id, {"version": payload.version, "stage": payload.stage}, ip=ip_of(request))
    db.commit()
    return {"id": rel.id, "stage": rel.stage, "version": rel.version, "gate_result": rel.gate_result}


@router.get("/releases")
def list_releases(target_id: str | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    stmt = select(Release).where(Release.organization_id == user.organization_id).order_by(Release.created_at.desc()).limit(200)
    if target_id:
        stmt = stmt.where(Release.target_id == target_id)
    return [{"id": r.id, "target_type": r.target_type, "target_id": r.target_id, "version": r.version, "stage": r.stage, "canary_percent": r.canary_percent,
             "gate_result": r.gate_result, "note": r.note, "created_at": r.created_at} for r in db.scalars(stmt)]


# ------------------------------------------------------------------ prompts
class PromptIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    template: str = Field(min_length=3)
    agent_role: str = ""
    variables: list[str] = Field(default_factory=lambda: ["input", "context"])
    notes: str = ""


@router.post("/prompts", status_code=201)
def create_prompt(payload: PromptIn, db: Session = Depends(get_db), user: User = Depends(require("prompt.write"))) -> dict:
    last = db.scalar(select(PromptVersion).where(PromptVersion.organization_id == user.organization_id, PromptVersion.name == payload.name).order_by(PromptVersion.version.desc()))
    pv = PromptVersion(organization_id=user.organization_id, name=payload.name, version=(last.version + 1) if last else 1, agent_role=payload.agent_role, template=payload.template,
                       variables=payload.variables, notes=payload.notes, created_by=user.id)
    db.add(pv)
    db.commit()
    return {"id": pv.id, "name": pv.name, "version": pv.version, "stage": pv.stage}


@router.get("/prompts")
def list_prompts(name: str | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    stmt = select(PromptVersion).where(PromptVersion.organization_id == user.organization_id).order_by(PromptVersion.name, PromptVersion.version.desc())
    if name:
        stmt = stmt.where(PromptVersion.name == name)
    return [{"id": p.id, "name": p.name, "version": p.version, "agent_role": p.agent_role, "template": p.template, "stage": p.stage, "notes": p.notes, "created_at": p.created_at} for p in db.scalars(stmt)]


@router.get("/prompts/diff")
def diff_prompts(a: str, b: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    import difflib

    pa, pb = (get_or_404(db, PromptVersion, i, user.organization_id, "prompt version") for i in (a, b))
    return {"a": {"name": pa.name, "version": pa.version}, "b": {"name": pb.name, "version": pb.version},
            "diff": list(difflib.unified_diff(pa.template.splitlines(), pb.template.splitlines(), f"v{pa.version}", f"v{pb.version}", lineterm=""))}


# ------------------------------------------------------------------ experiments (A/B)
class ExperimentIn(BaseModel):
    name: str
    kind: str = Field(pattern="^(prompt|model|agent_config|workflow)$")
    dataset_id: str
    dataset_version: int | None = None
    variants: list[dict] = Field(min_length=2, max_length=6)


def _exp(e: Experiment) -> dict:
    return {"id": e.id, "name": e.name, "kind": e.kind, "status": e.status, "variants": e.variants, "results": e.results, "winner": e.winner, "mode": e.mode,
            "created_at": e.created_at, "finished_at": e.finished_at}


@router.post("/experiments", status_code=201)
def create_experiment(payload: ExperimentIn, db: Session = Depends(get_db), user: User = Depends(require("experiment.run"))) -> dict:
    try:
        datasets.get_version(db, user.organization_id, payload.dataset_id, payload.dataset_version)
    except datasets.DatasetError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    exp = Experiment(organization_id=user.organization_id, name=payload.name, kind=payload.kind, dataset_id=payload.dataset_id, dataset_version=payload.dataset_version,
                     variants=payload.variants, status="pending", created_by=user.id)
    db.add(exp)
    db.commit()
    _bg(exp_mod.run_experiment, exp.id, user.organization_id, user.id)
    db.expire_all()
    return _exp(db.get(Experiment, exp.id))


@router.get("/experiments")
def list_experiments(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    return [_exp(e) for e in db.scalars(select(Experiment).where(Experiment.organization_id == user.organization_id).order_by(Experiment.created_at.desc()).limit(100))]


@router.get("/experiments/{experiment_id}")
def get_experiment(experiment_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    return _exp(get_or_404(db, Experiment, experiment_id, user.organization_id, "experiment"))
