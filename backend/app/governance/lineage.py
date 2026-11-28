"""Data lineage: which sources fed which execution step."""
from ..database import db_lock, session_scope
from ..models_platform import LineageRecord


def record_documents(org_id: str, execution_id: str, step_key: str, results: list[dict]) -> None:
    seen = set()
    with db_lock, session_scope(org_id) as db:
        for r in results:
            if r.get("document_id") in seen:
                continue
            seen.add(r.get("document_id"))
            db.add(LineageRecord(organization_id=org_id, execution_id=execution_id, step_key=step_key, source_type="document", source_id=r.get("document_id"),
                                 target_type="agent_step", target_id=step_key, detail={"filename": r.get("filename"), "chunk_id": r.get("chunk_id"), "score": r.get("score")}))
