from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def ip_of(request: Request) -> str | None:
    return request.client.host if request.client else None


def get_or_404(db: Session, model, obj_id: str, org_id: str, what: str = "resource"):
    obj = db.get(model, obj_id)
    if obj is None or getattr(obj, "organization_id", org_id) != org_id:
        raise HTTPException(status_code=404, detail=f"{what} not found")
    return obj


def page(db: Session, stmt, limit: int, offset: int):
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    return total, list(db.scalars(stmt.limit(min(max(limit, 1), 200)).offset(max(offset, 0))))
