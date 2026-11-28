"""PII / secret detection and masking. Used for logs, prompts (when policy says so) and outputs."""
import re
from dataclasses import dataclass

_PATTERNS: dict[str, re.Pattern] = {
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "phone": re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{3,5}\)?[\s-]?)\d{3,4}[\s-]?\d{3,4}(?!\d)"),
    "aadhaar": re.compile(r"(?<!\d)\d{4}\s\d{4}\s\d{4}(?!\d)"),
    "pan": re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "credit_card": re.compile(r"\b\d(?:[ -]?\d){12,18}\b"),
    "ip_address": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
}
_SECRET_PATTERNS: dict[str, re.Pattern] = {
    "api_key": re.compile(r"\b(?:sk|gsk|pk|rk)[-_][A-Za-z0-9_-]{16,}\b"),
    "bearer": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "password_assignment": re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)\s*[=:]\s*\S{6,}"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
}


def _luhn(number: str) -> bool:
    digits = [int(c) for c in number if c.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


@dataclass
class Finding:
    kind: str
    start: int
    end: int
    category: str  # pii|secret


def detect(text: str, include_pii: bool = True, include_secrets: bool = True) -> list[Finding]:
    findings: list[Finding] = []
    if include_secrets:
        for kind, pattern in _SECRET_PATTERNS.items():
            findings += [Finding(kind, m.start(), m.end(), "secret") for m in pattern.finditer(text)]
    if include_pii:
        for kind, pattern in _PATTERNS.items():
            for m in pattern.finditer(text):
                value = m.group(0)
                if kind == "credit_card" and not _luhn(value):
                    continue
                if kind == "phone" and sum(c.isdigit() for c in value) < 10:
                    continue
                if kind == "ip_address" and any(int(p) > 255 for p in value.split(".")):
                    continue
                findings.append(Finding(kind, m.start(), m.end(), "pii"))
    return findings


def mask(text: str, include_pii: bool = True, include_secrets: bool = True) -> tuple[str, list[Finding]]:
    """Replace sensitive spans with [REDACTED:<kind>]. Overlaps resolved left-to-right, longest first."""
    findings = sorted(detect(text, include_pii, include_secrets), key=lambda f: (f.start, -(f.end - f.start)))
    out: list[str] = []
    cursor = 0
    kept: list[Finding] = []
    for f in findings:
        if f.start < cursor:
            continue
        out.append(text[cursor:f.start])
        out.append(f"[REDACTED:{f.kind}]")
        cursor = f.end
        kept.append(f)
    out.append(text[cursor:])
    return "".join(out), kept


def redact_secrets(text: str) -> str:
    return mask(text, include_pii=False, include_secrets=True)[0]


def redact_obj(value, include_pii: bool = False):
    """Recursively redact strings inside dict/list structures (used for logs)."""
    if isinstance(value, str):
        return mask(value, include_pii=include_pii, include_secrets=True)[0]
    if isinstance(value, dict):
        sensitive = {"password", "secret", "api_key", "authorization", "token", "access_token", "refresh_token", "key"}
        return {k: ("[REDACTED]" if str(k).lower() in sensitive else redact_obj(v, include_pii)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_obj(v, include_pii) for v in value]
    return value
