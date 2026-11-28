"""Input / output validation rules."""
from dataclasses import dataclass, field

from .redaction import detect

MAX_INPUT_CHARS = 20000
MAX_OUTPUT_CHARS = 60000


@dataclass
class ValidationResult:
    ok: bool
    issues: list[str] = field(default_factory=list)


def validate_input(text: str) -> ValidationResult:
    issues: list[str] = []
    if not text or not text.strip():
        issues.append("empty_input")
    if len(text or "") > MAX_INPUT_CHARS:
        issues.append("input_too_long")
    if "\x00" in (text or ""):
        issues.append("null_byte")
    return ValidationResult(not issues, issues)


def validate_output(text: str, allow_pii: bool = True) -> ValidationResult:
    issues: list[str] = []
    if len(text or "") > MAX_OUTPUT_CHARS:
        issues.append("output_too_long")
    kinds = {f.kind for f in detect(text or "", include_pii=not allow_pii, include_secrets=True)}
    issues += [f"leaked_{k}" for k in sorted(kinds)]
    return ValidationResult(not issues, issues)
