"""Executes evaluation runs against a workflow, an agent version or a prompt version and scores each case."""
import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from ..database import db_lock, session_scope
from ..models import Agent, Workflow, WorkflowExecution, now_utc
from ..models_platform import AgentVersion, EvalCaseResult, EvalRun, EvalTestCase, PromptVersion, ToolCall
from ..orchestration import service
from ..orchestration.engine import load_checkpointed_state, run_execution
from ..orchestration.gateway import CallContext, call_llm
from ..providers.base import LLMRequest, LLMResponse
from ..util import latency_summary, mean
from . import datasets, judge, metrics, regression


def judge_llm(org_id: str, model: str | None = None):
    def llm(req: LLMRequest) -> LLMResponse:
        ctx = CallContext(org_id=org_id, purpose="judge", agent_role="judge", use_cache=False)
        return call_llm(ctx, role="reviewer", instructions="verification of output quality", prompt=req.prompt, json_mode=True, model_override=model).response
    return llm


def _run_case(org_id: str, user_id: str | None, run: EvalRun, case: EvalTestCase) -> dict:
    t0 = time.perf_counter()
    out = {"output": "", "contexts": list(case.contexts), "tools": [], "status": "failed", "events": [], "execution_id": None, "tokens": 0, "cost": 0.0, "verdict": None, "revisions": 0, "error": None}
    try:
        if run.target_type == "workflow":
            with db_lock, session_scope(org_id) as db:
                wf = db.get(Workflow, run.target_id)
                ex = service.create_execution(db, org_id=org_id, user_id=user_id, workflow=wf, input_text=case.input_text, mode="evaluation", extra_context=list(case.contexts),
                                              state_extras=run.config.get("state") or None)
                exec_id = ex.id
            run_execution(exec_id)
            with session_scope(org_id) as db:
                ex = db.get(WorkflowExecution, exec_id)
                out.update(output=ex.output_text, status=ex.status, execution_id=exec_id, tokens=ex.total_tokens, cost=ex.actual_cost, revisions=ex.revision_count, error=ex.error_message,
                           events=[{"event_type": e.event_type, "step_key": e.step_key} for e in ex.events])
                out["tools"] = [{"name": t.tool_name, "args": t.args} for t in db.scalars(select(ToolCall).where(ToolCall.execution_id == exec_id, ToolCall.status == "ok"))]
                rev = next((e.message for e in reversed(ex.events) if e.agent_role == "reviewer" and e.event_type == "agent.completed"), "")
                out["verdict"] = "REVISE" if rev.upper().startswith("REVISE") else "APPROVED" if rev.upper().startswith("APPROVED") else None
            state = load_checkpointed_state(org_id, exec_id)
            out["contexts"] += [e for s in state["outputs"].values() if s for e in s.get("evidence", []) if e not in out["contexts"]]
        else:
            with session_scope(org_id) as db:
                if run.target_type == "agent":
                    av = db.scalar(select(AgentVersion).where(AgentVersion.agent_id == run.target_id, AgentVersion.version == run.target_version))
                    agent = db.get(Agent, run.target_id)
                    role, system, template = agent.role.lower(), (av.spec.get("system_prompt") if av else agent.system_prompt), None
                else:
                    pv = db.scalar(select(PromptVersion).where(PromptVersion.id == run.target_id))
                    role, system, template = (pv.agent_role or "writer"), "", pv.template
            ctxt = "\n".join(case.contexts)
            prompt = template.replace("{input}", case.input_text).replace("{context}", ctxt) if template else f"Task: {case.input_text}\nContext:\n{ctxt}"
            res = call_llm(CallContext(org_id=org_id, user_id=user_id, purpose="experiment", agent_role=role, use_cache=False), role=role, instructions="", prompt=prompt, system=system or "",
                           model_override=run.config.get("model"))
            out.update(output=res.response.text, status="succeeded", tokens=res.response.total_tokens, cost=res.actual_cost)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:500]
    out["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    return out


def execute_run(run_id: str, org_id: str, user_id: str | None = None) -> str:
    with db_lock, session_scope(org_id) as db:
        run = db.get(EvalRun, run_id)
        run.status, run.started_at = "running", now_utc()
        ds, ver = datasets.get_version(db, org_id, run.dataset_id, run.dataset_version)
        cases = datasets.cases_of(db, ver.id)
        for c in cases:
            db.expunge(c)
        db.expunge(run)
    threshold = float(run.config.get("pass_threshold", 0.6))
    use_judge = run.evaluator in ("judge", "both")
    workers = max(1, min(int(run.config.get("concurrency", 1)), 4))

    def one(case: EvalTestCase) -> EvalCaseResult:
        out = _run_case(org_id, user_id, run, case)
        scores = metrics.evaluate_case(question=case.input_text, answer=out["output"], contexts=out["contexts"], reference=case.reference_answer, criteria=case.criteria or None,
                                       expected_tools=case.expected_tools, actual_tools=out["tools"], status=out["status"], events=out["events"], reviewer_verdict=out["verdict"],
                                       revisions=out["revisions"], pass_threshold=threshold)
        verdict = {}
        if use_judge and out["output"]:
            try:
                jr = judge.judge(judge_llm(org_id, run.config.get("judge_model")), case.input_text, out["output"], out["contexts"], case.reference_answer, run.config.get("rubric"))
                verdict = jr.as_dict()
                if jr.parse_ok:
                    scores["metrics"]["judge_score"] = jr.normalized
                    if run.evaluator == "judge":
                        scores["overall"] = jr.normalized
                    else:
                        scores["overall"] = round((scores["overall"] + jr.normalized) / 2, 4)
                    scores["passed"] = scores["overall"] >= threshold and scores["metrics"]["task_completion"] == 1.0
            except Exception as exc:  # noqa: BLE001
                verdict = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        return EvalCaseResult(organization_id=org_id, run_id=run_id, test_case_id=case.id, output_text=out["output"], scores={**scores["metrics"], "overall": scores["overall"],
                              "unsupported_claims": scores["unsupported_claims"]}, judge=verdict, passed=scores["passed"], latency_ms=out["latency_ms"], tokens=out["tokens"],
                              cost=out["cost"], error=out["error"], execution_id=out["execution_id"])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, cases))
    with db_lock, session_scope(org_id) as db:
        for r in results:
            db.add(r)
        db.flush()
        names = sorted({k for r in results for k, v in r.scores.items() if isinstance(v, (int, float)) and k != "overall"})
        summary = {"cases": len(results), "pass_rate": round(sum(r.passed for r in results) / len(results), 4) if results else None,
                   "overall": round(mean(r.scores["overall"] for r in results) or 0, 4) if results else None,
                   "metrics": {n: (round(mean(r.scores[n] for r in results if r.scores.get(n) is not None), 4) if any(r.scores.get(n) is not None for r in results) else None) for n in names},
                   "completion_rate": round(sum(1 for r in results if r.scores.get("task_completion") == 1.0) / len(results), 4) if results else None,
                   "errors": sum(1 for r in results if r.error), "latency_ms": latency_summary([r.latency_ms for r in results]), "tokens": sum(r.tokens for r in results),
                   "cost_usd": round(sum(r.cost for r in results), 8), "evaluator": run.evaluator,
                   "method_note": "lexical-proxy metrics" + (" + LLM judge (model opinion, not ground truth)" if use_judge else "")}
        live = db.get(EvalRun, run_id)
        live.summary, live.status, live.finished_at = summary, "completed", now_utc()
        base = regression.latest_baseline(db, org_id, live) if not live.baseline_run_id else db.get(EvalRun, live.baseline_run_id)
        comparison = None
        if base and base.status == "completed":
            live.baseline_run_id = base.id
            base_cases = list(db.scalars(select(EvalCaseResult).where(EvalCaseResult.run_id == base.id)))
            comparison = regression.compare(base.summary, summary, base_cases, results)
        live.gate = {**regression.evaluate_gate(db, org_id, live, comparison), "comparison": comparison}
    return run_id
