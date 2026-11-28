"""Provider factory with per-tenant credentials (encrypted in DB) falling back to environment keys."""
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..guardrails import crypto
from ..models_platform import ProviderCredential
from .base import Provider, ProviderError
from .http_adapters import AnthropicProvider, GeminiProvider, OpenAICompatibleProvider
from .mock import DeterministicMockProvider

SUPPORTED = ("mock", "openai", "groq", "anthropic", "gemini")
_overrides: dict[str, Callable[[], Provider]] = {}  # test / extension hook; also used by chaos wrappers


def register_provider_override(name: str, factory: Callable[[], Provider] | None) -> None:
    if factory is None:
        _overrides.pop(name, None)
    else:
        _overrides[name] = factory


def clear_overrides() -> None:
    _overrides.clear()


def _api_key(provider: str, org_id: str | None, db: Session | None) -> str | None:
    if db is not None and org_id:
        cred = db.scalar(select(ProviderCredential).where(ProviderCredential.organization_id == org_id, ProviderCredential.provider == provider))
        if cred:
            key = crypto.decrypt(cred.encrypted_key)
            if key:
                return key
    s = get_settings()
    return {"openai": s.openai_api_key, "groq": s.groq_api_key, "anthropic": s.anthropic_api_key, "gemini": s.gemini_api_key}.get(provider)


def get_provider(name: str, org_id: str | None = None, db: Session | None = None) -> Provider:
    if name in _overrides:
        return _overrides[name]()
    s = get_settings()
    if name == "mock":
        return DeterministicMockProvider()
    key = _api_key(name, org_id, db)
    if name == "openai":
        return OpenAICompatibleProvider("openai", key, s.openai_base_url)
    if name == "groq":
        return OpenAICompatibleProvider("groq", key, s.groq_base_url)
    if name == "anthropic":
        return AnthropicProvider(key, s.anthropic_base_url)
    if name == "gemini":
        return GeminiProvider(key, s.gemini_base_url)
    raise ProviderError("bad_request", f"unknown provider '{name}'", name)


def provider_available(name: str, org_id: str | None = None, db: Session | None = None) -> bool:
    if name in _overrides or name == "mock":
        return True
    return name in SUPPORTED and bool(_api_key(name, org_id, db))
