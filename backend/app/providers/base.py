"""Provider abstraction. Core code only depends on these types, never on a vendor SDK."""
from dataclasses import dataclass, field
from typing import Protocol


class ProviderError(Exception):
    """kind: timeout | rate_limit | unavailable | invalid_response | auth | bad_request | unknown"""

    RETRYABLE = {"timeout", "rate_limit", "unavailable", "invalid_response", "unknown"}

    def __init__(self, kind: str, message: str, provider: str = "", status_code: int | None = None) -> None:
        super().__init__(message)
        self.kind, self.provider, self.status_code = kind, provider, status_code

    @property
    def retryable(self) -> bool:
        return self.kind in self.RETRYABLE


@dataclass
class LLMRequest:
    prompt: str
    system: str = ""
    role: str = "generic"
    model: str = ""
    temperature: float = 0.0
    max_tokens: int = 1024
    json_mode: bool = False
    timeout: float = 60.0
    metadata: dict = field(default_factory=dict)


@dataclass
class LLMResponse:
    text: str
    input_tokens: int
    output_tokens: int
    model: str
    provider: str
    latency_ms: int = 0
    raw: dict = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class Provider(Protocol):
    name: str

    def generate(self, request: LLMRequest) -> LLMResponse: ...

    def health(self) -> bool: ...
