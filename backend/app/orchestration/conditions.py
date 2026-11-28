"""Tiny, safe condition language for conditional routing between steps.

  always
  input_contains:<text>
  contains:<step_key>:<text>        not_contains:<step_key>:<text>
  verdict:<step_key>:approved|revise
"""


class ConditionError(ValueError):
    pass


def validate_condition(cond: str | None, known_keys: set[str]) -> None:
    if not cond or cond == "always":
        return
    kind, _, rest = cond.partition(":")
    if kind == "input_contains" and rest:
        return
    if kind in {"contains", "not_contains", "verdict"}:
        key, _, arg = rest.partition(":")
        if key in known_keys and arg:
            return
    raise ConditionError(f"invalid condition '{cond}'")


def evaluate_condition(cond: str | None, outputs: dict, input_text: str) -> bool:
    if not cond or cond == "always":
        return True
    kind, _, rest = cond.partition(":")
    if kind == "input_contains":
        return rest.lower() in input_text.lower()
    key, _, arg = rest.partition(":")
    text = ((outputs.get(key) or {}).get("text") or "").lower()
    if kind == "contains":
        return arg.lower() in text
    if kind == "not_contains":
        return arg.lower() not in text
    if kind == "verdict":
        return text.startswith(arg.lower())
    raise ConditionError(f"invalid condition '{cond}'")
