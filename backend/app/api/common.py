from fastapi import HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def paginate(db: Session, stmt, response: Response, limit: int = 50, offset: int = 0):
    limit = max(1, min(limit, 200))
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    response.headers["X-Total-Count"] = str(total or 0)
    return list(db.scalars(stmt.limit(limit).offset(max(0, offset))))


def get_owned(db: Session, model, ident: str, org_id: str, label: str = "Resource"):
    obj = db.get(model, ident)
    if obj is None or getattr(obj, "organization_id", None) != org_id:
        raise HTTPException(status_code=404, detail=f"{label} not found")
    return obj


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def tools_to_json(tools: list) -> list[dict]:
    return [t if isinstance(t, dict) else (t.model_dump() if hasattr(t, "model_dump") else {"name": t, "args": {}}) for t in tools] if tools else []
