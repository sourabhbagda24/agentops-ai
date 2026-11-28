"""Response caching: exact-match (optionally Redis-backed) plus conservative semantic matching."""
import hashlib
import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import now_utc, utc
from ..models_platform import CacheEntry
from ..util import cosine

SEMANTIC_THRESHOLD = 0.97
DEFAULT_TTL = timedelta(hours=24)
_NUM = re.compile(r"\d+(?:\.\d+)?")


def normalize(prompt: str) -> str:
    return re.sub(r"\s+", " ", prompt.lower()).strip()


def key_hash(model_key: str, role: str, prompt: str) -> str:
    return hashlib.sha256(f"{model_key}|{role}|{normalize(prompt)}".encode()).hexdigest()


def _redis():
    url = get_settings().redis_url
    if not url:
        return None
    import redis

    return redis.Redis.from_url(url)


def lookup(db: Session, org_id: str, model_key: str, role: str, prompt: str, allow_semantic: bool = True) -> tuple[CacheEntry | None, str | None]:
    """Returns (entry, kind) where kind is 'exact' or 'semantic'."""
    h = key_hash(model_key, role, prompt)
    now = now_utc()
    entry = db.scalar(select(CacheEntry).where(CacheEntry.organization_id == org_id, CacheEntry.model_key == model_key, CacheEntry.key_hash == h))
    if entry and (entry.expires_at is None or utc(entry.expires_at) > now):
        entry.hits += 1
        return entry, "exact"
    if not allow_semantic:
        return None, None
    norm = normalize(prompt)
    recent = db.scalars(select(CacheEntry).where(CacheEntry.organization_id == org_id, CacheEntry.model_key == model_key, CacheEntry.role == role)
                        .order_by(CacheEntry.created_at.desc()).limit(200))
    nums = sorted(_NUM.findall(norm))
    for cand in recent:
        if cand.expires_at and utc(cand.expires_at) <= now:
            continue
        # Same numbers are required: "revenue 10" and "revenue 12" must never share an answer.
        if sorted(_NUM.findall(cand.prompt_norm)) == nums and cosine(norm, cand.prompt_norm) >= SEMANTIC_THRESHOLD:
            cand.hits += 1
            return cand, "semantic"
    return None, None


def store(db: Session, org_id: str, model_key: str, role: str, prompt: str, response: str, input_tokens: int, output_tokens: int, ttl: timedelta = DEFAULT_TTL) -> None:
    h = key_hash(model_key, role, prompt)
    existing = db.scalar(select(CacheEntry).where(CacheEntry.organization_id == org_id, CacheEntry.model_key == model_key, CacheEntry.key_hash == h))
    if existing:
        existing.response_text, existing.expires_at = response, now_utc() + ttl
        return
    db.add(CacheEntry(organization_id=org_id, model_key=model_key, role=role, key_hash=h, prompt_norm=normalize(prompt), response_text=response,
                      input_tokens=input_tokens, output_tokens=output_tokens, expires_at=now_utc() + ttl))
