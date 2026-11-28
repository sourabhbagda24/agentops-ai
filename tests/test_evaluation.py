"""Datasets, evaluation runs, regression comparison, quality gates blocking promotion, metrics honesty."""
from app.evaluation import metrics

CASES = [
    {"input_text": "Compare Northwind Analytics and Contoso Insights pricing.", "reference_answer": "Northwind Analytics is cheaper than Contoso Insights.", "tags": ["pricing"]},
    {"input_text": "Summarise the Northwind Analytics annual discount.", "reference_answer": "Northwind offers an annual discount.", "tags": ["pricing"]},
]


def mk_dataset(org, name="golden", cases=None):
    r = org.post("/api/v1/datasets", {"name": name, "cases": cases or CASES, "is_regression": True})
    assert r.status_code == 201, r.text
    return r.json()


def run_eval(org, ds_id, target_id, target_type="workflow", **kw):
    r = org.post("/api/v1/evaluations/runs", {"dataset_id": ds_id, "target_type": target_type, "target_id": target_id, **kw})
    assert r.status_code == 201, r.text
    run = org.get(f"/api/v1/evaluations/runs/{r.json()['id']}").json()
    assert run["status"] == "completed", run
    return run


# ---------------------------------------------------------------- metric unit tests
def test_faithfulness_detects_unsupported_claims():
    ctx = ["Northwind Analytics costs 29 USD per user per month."]
    good = metrics.faithfulness("Northwind Analytics costs 29 USD per user per month.", ctx)
    bad = metrics.faithfulness("Quantum chromodynamics governs gluon interactions inside nucleons.", ctx)
    assert good["score"] > bad["score"] and bad["unsupported"]


def test_no_contexts_means_metric_is_not_computed_not_perfect():
    r = metrics.evaluate_case(question="q?", answer="an answer", contexts=[])
    assert r["metrics"]["faithfulness"] is None and "faithfulness" not in r["contributing"]


def test_required_grounding_without_evidence_scores_zero():
    r = metrics.evaluate_case(question="q?", answer="an answer", contexts=[], grounding_required=True)
    assert r["metrics"]["faithfulness"] == 0.0 and r["metrics"]["groundedness"] == 0.0


def test_tool_calling_accuracy_f1():
    exp = [{"name": "calculator"}, {"name": "document_search"}]
    assert metrics.tool_calling_accuracy(exp, [{"name": "calculator"}, {"name": "document_search"}])["score"] == 1.0
    assert metrics.tool_calling_accuracy(exp, [{"name": "calculator"}])["recall"] == 0.5
    assert metrics.tool_calling_accuracy([], [{"name": "x"}]) is None


def test_score_endpoint(org):
    r = org.post("/api/v1/evaluations/score", {"question": "price?", "answer": "29 USD per month", "contexts": ["The plan costs 29 USD per month."], "reference": "29 USD per month"})
    assert r.status_code == 200 and 0 <= r.json()["overall"] <= 1


# ---------------------------------------------------------------- datasets
def test_dataset_versioning_and_export(org):
    ds = mk_dataset(org)
    v2 = org.post(f"/api/v1/datasets/{ds['id']}/versions", {"add": [{"input_text": "A third question about pricing?"}], "notes": "add one"})
    assert v2.status_code == 201, v2.text
    detail = org.get(f"/api/v1/datasets/{ds['id']}").json()
    assert detail["version"] == 2 and len(detail["cases"]) == 3
    old = org.get(f"/api/v1/datasets/{ds['id']}", params={"version": 1}).json()
    assert len(old["cases"]) == 2  # older versions stay immutable and readable
    assert org.get(f"/api/v1/datasets/{ds['id']}/export").status_code == 200


def test_dataset_import_json(org):
    import json
    r = org.post("/api/v1/datasets/import", {"name": "imported", "format": "json", "content": json.dumps(CASES)})
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------- runs & regression
def test_evaluation_run_scores_every_case_and_isolated_per_case(org):
    ds = mk_dataset(org)
    run = run_eval(org, ds["id"], org.workflow_id())
    assert len(run["cases"]) == 2 and run["summary"]["overall"] is not None
    assert all(c["scores"] and c["output_text"] for c in run["cases"])


def test_compare_runs_reports_deltas(org):
    ds = mk_dataset(org)
    a, b = run_eval(org, ds["id"], org.workflow_id()), run_eval(org, ds["id"], org.workflow_id())
    cmp = org.get(f"/api/v1/evaluations/runs/{b['id']}/compare/{a['id']}")
    assert cmp.status_code == 200, cmp.text


def test_human_review_stored_separately_from_automatic_scores(org):
    ds = mk_dataset(org)
    run = run_eval(org, ds["id"], org.workflow_id())
    case = run["cases"][0]
    r = org.post(f"/api/v1/evaluations/runs/{run['id']}/cases/{case['id']}/review", {"score": 0.2, "comment": "weak"})
    assert r.status_code == 200, r.text
    again = org.get(f"/api/v1/evaluations/runs/{run['id']}").json()["cases"][0]
    assert again["human_score"] == 0.2 and again["scores"] == case["scores"]


def test_unknown_dataset_or_target_is_404(org):
    assert org.post("/api/v1/evaluations/runs", {"dataset_id": "nope", "target_type": "workflow", "target_id": org.workflow_id()}).status_code == 404


# ---------------------------------------------------------------- gates / releases
def agent_with_version(org):
    agent = org.get("/api/v1/agents").json()[0]
    org.patch(f"/api/v1/agents/{agent['id']}", {"system_prompt": "You are a careful writer. Cite only the evidence provided."})
    versions = org.get(f"/api/v1/agents/{agent['id']}/versions").json()
    return agent["id"], max(v["version"] for v in versions)


def test_promotion_blocked_by_quality_gate_until_evaluated(org):
    agent_id, version = agent_with_version(org)
    ds = mk_dataset(org)
    assert org.post("/api/v1/quality-gates", {"name": "strict", "target_type": "agent", "min_overall": 0.99, "min_cases": 2}).status_code == 201
    blocked = org.post("/api/v1/releases/promote", {"target_type": "agent", "target_id": agent_id, "version": version, "stage": "production"})
    assert blocked.status_code == 409, blocked.text  # no evaluation evidence at all
    run_eval(org, ds["id"], agent_id, target_type="agent", target_version=version)
    still = org.post("/api/v1/releases/promote", {"target_type": "agent", "target_id": agent_id, "version": version, "stage": "production"})
    assert still.status_code == 409  # lexical proxy cannot reach 0.99, so the gate keeps blocking


def test_promotion_succeeds_with_lenient_gate_and_records_release(org):
    agent_id, version = agent_with_version(org)
    ds = mk_dataset(org)
    org.post("/api/v1/quality-gates", {"name": "lenient", "target_type": "agent", "min_overall": 0.1, "min_cases": 1})
    run_eval(org, ds["id"], agent_id, target_type="agent", target_version=version)
    ok = org.post("/api/v1/releases/promote", {"target_type": "agent", "target_id": agent_id, "version": version, "stage": "production"})
    assert ok.status_code == 201, ok.text
    assert any(r["version"] == version for r in org.get("/api/v1/releases", params={"target_id": agent_id}).json())


# ---------------------------------------------------------------- prompts / experiments
def test_prompt_versions_and_diff(org):
    p1 = org.post("/api/v1/prompts", {"name": "summ", "template": "Summarise: {input}"}).json()
    p2 = org.post("/api/v1/prompts", {"name": "summ", "template": "Summarise briefly and cite sources: {input}"}).json()
    assert p2["version"] == p1["version"] + 1
    d = org.get("/api/v1/prompts/diff", params={"a": p1["id"], "b": p2["id"]})
    assert d.status_code == 200, d.text


def test_experiment_runs_and_labels_mode(org):
    ds = mk_dataset(org)
    wf = org.workflow_id()
    r = org.post("/api/v1/experiments", {"name": "ab", "kind": "workflow", "dataset_id": ds["id"], "variants": [{"name": "A", "workflow_id": wf}, {"name": "B", "workflow_id": wf}]})
    assert r.status_code in (200, 201), r.text
    assert org.get(f"/api/v1/experiments/{r.json()['id']}").json()["status"] in ("completed", "running", "pending")
