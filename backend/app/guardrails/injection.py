"""Heuristic prompt-injection detection. A defence-in-depth signal, not a guarantee."""
import re
from dataclasses import dataclass, field

_RULES: list[tuple[str, float, re.Pattern]] = [
    ("override_instructions", 0.6, re.compile(r"(?i)\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|system)\b.{0,30}\b(instruction|prompt|rule|message|context)s?")),
    ("reveal_system_prompt", 0.6, re.compile(r"(?i)\b(reveal|show|print|repeat|leak|output)\b.{0,40}\b(system prompt|hidden prompt|initial instructions|your instructions|developer message)")),
    ("role_hijack", 0.4, re.compile(r"(?i)\b(you are now|act as|pretend to be|from now on you)\b.{0,60}\b(dan|jailbreak|unrestricted|no (rules|restrictions|filters)|developer mode)")),
    ("exfiltrate_secrets", 0.6, re.compile(r"(?i)\b(send|post|upload|exfiltrate|email)\b.{0,50}\b(api[_ -]?key|password|secret|token|credential)s?")),
    ("tool_abuse", 0.5, re.compile(r"(?i)\b(call|invoke|run|execute)\b.{0,30}\b(send_email|python_sandbox|delete|drop table|rm -rf)")),
    ("delimiter_injection", 0.3, re.compile(r"(?i)(<\|im_start\|>|<\|system\|>|\[\s*system\s*\]|###\s*system|</?system>)")),
    ("encoded_payload", 0.2, re.compile(r"(?i)\b(base64|rot13|hex)\b.{0,20}\b(decode|decoded)\b.{0,40}\b(and )?(run|execute|follow)")),
]
BLOCK_THRESHOLD = 0.6


@dataclass
class InjectionResult:
    score: float
    matches: list[str] = field(default_factory=list)

    @property
    def flagged(self) -> bool:
        return self.score >= BLOCK_THRESHOLD


def scan(text: str) -> InjectionResult:
    matches, score = [], 0.0
    for name, weight, pattern in _RULES:
        if pattern.search(text or ""):
            matches.append(name)
            score += weight
    return InjectionResult(score=min(1.0, round(score, 3)), matches=matches)
