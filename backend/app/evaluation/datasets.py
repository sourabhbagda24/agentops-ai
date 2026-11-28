"""Evaluation datasets: versioned (copy-on-write), import/export, regression flag."""
import csv
import io
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models_platform import EvalDataset, EvalDatasetVersion, EvalTestCase


class DatasetError(Exception):
    pass


def _case(org_id: str, version_id: str, pos: int, c: dict) -> EvalTestCase:
    if not str(c.get("input_text", "")).strip():
        raise DatasetError(f"test case {pos + 1} has no input_text")
    return EvalTestCase(organization_id=org_id, dataset_version_id=version_id, position=pos, input_text=c["input_text"], reference_answer=c.get("reference_answer"),
                        contexts=list(c.get("contexts") or []), expected_tools=list(c.get("expected_tools") or []), criteria=dict(c.get("criteria") or {}), tags=list(c.get("tags") or []))


def create_dataset(db: Session, org_id: str, name: str, cases: list[dict], description: str = "", task_type: str = "general", is_regression: bool = False) -> EvalDataset:
    if db.scalar(select(EvalDataset.id).where(EvalDataset.organization_id == org_id, EvalDataset.name == name)):
        raise DatasetError("a dataset with this name already exists")
    ds = EvalDataset(organization_id=org_id, name=name, description=description, task_type=task_type, is_regression=is_regression, current_version=1)
    db.add(ds)
    db.flush()
    ver = EvalDatasetVersion(organization_id=org_id, dataset_id=ds.id, version=1, notes="initial")
    db.add(ver)
    db.flush()
    for i, c in enumerate(cases):
        db.add(_case(org_id, ver.id, i, c))
    db.commit()
    return ds


def get_version(db: Session, org_id: str, dataset_id: str, version: int | None = None) -> tuple[EvalDataset, EvalDatasetVersion]:
    ds = db.scalar(select(EvalDataset).where(EvalDataset.id == dataset_id, EvalDataset.organization_id == org_id))
    if not ds:
        raise DatasetError("dataset not found")
    ver = db.scalar(select(EvalDatasetVersion).where(EvalDatasetVersion.dataset_id == ds.id, EvalDatasetVersion.version == (version or ds.current_version)))
    if not ver:
        raise DatasetError("dataset version not found")
    return ds, ver


def cases_of(db: Session, version_id: str) -> list[EvalTestCase]:
    return list(db.scalars(select(EvalTestCase).where(EvalTestCase.dataset_version_id == version_id).order_by(EvalTestCase.position)))


def new_version(db: Session, org_id: str, dataset_id: str, add: list[dict] | None = None, remove_ids: list[str] | None = None, notes: str = "") -> EvalDatasetVersion:
    ds, cur = get_version(db, org_id, dataset_id)
    ver = EvalDatasetVersion(organization_id=org_id, dataset_id=ds.id, version=ds.current_version + 1, notes=notes)
    db.add(ver)
    db.flush()
    pos = 0
    for c in cases_of(db, cur.id):
        if c.id in (remove_ids or []):
            continue
        db.add(EvalTestCase(organization_id=org_id, dataset_version_id=ver.id, position=pos, input_text=c.input_text, reference_answer=c.reference_answer, contexts=c.contexts,
                            expected_tools=c.expected_tools, criteria=c.criteria, tags=c.tags))
        pos += 1
    for c in add or []:
        db.add(_case(org_id, ver.id, pos, c))
        pos += 1
    ds.current_version = ver.version
    db.commit()
    return ver


def parse_import(fmt: str, content: str) -> list[dict]:
    if fmt == "json":
        data = json.loads(content)
        rows = data.get("cases", data) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise DatasetError("JSON must be a list of cases or {\"cases\": [...]}")
        return rows
    if fmt == "csv":
        out = []
        for row in csv.DictReader(io.StringIO(content)):
            out.append({"input_text": row.get("input") or row.get("input_text", ""), "reference_answer": row.get("reference_answer") or row.get("expected") or None,
                        "contexts": [c for c in (row.get("contexts") or "").split("||") if c], "expected_tools": [{"name": t} for t in (row.get("expected_tools") or "").split("|") if t],
                        "tags": [t for t in (row.get("tags") or "").split("|") if t]})
        return out
    raise DatasetError("format must be json or csv")


def export(db: Session, org_id: str, dataset_id: str, fmt: str = "json", version: int | None = None) -> str:
    ds, ver = get_version(db, org_id, dataset_id, version)
    cases = cases_of(db, ver.id)
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["input", "reference_answer", "contexts", "expected_tools", "tags"])
        for c in cases:
            w.writerow([c.input_text, c.reference_answer or "", "||".join(c.contexts), "|".join(t["name"] for t in c.expected_tools), "|".join(c.tags)])
        return buf.getvalue()
    return json.dumps({"name": ds.name, "version": ver.version, "cases": [{"input_text": c.input_text, "reference_answer": c.reference_answer, "contexts": c.contexts, "expected_tools": c.expected_tools,
                                                                         "criteria": c.criteria, "tags": c.tags} for c in cases]}, indent=2)
