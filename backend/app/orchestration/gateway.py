"""LLM gateway: single choke point for every model call.
Handles routing, budgets, cache, retry w/ backoff, circuit breaker, fallback models, usage + cost records and metrics."""
import hashlib
import time
from dataclasses import dataclass, field

from ..config import get_settings
from ..cost import budget as budget_mod
from ..cost import cache as cache_mod
from ..database import db_lock, session_scope
from ..guardrails.redaction import mask, redact_secrets
from ..models_platform import LLMCall, ModelConfig
from ..observability import metrics
from ..observability.tracer import SpanHandle, Tracer
from ..providers.base import LLMRequest, LLMResponse, ProviderError
from ..providers.pricing import compute_cost, estimate_call_cost
from ..providers.registry import get_provider
from ..reliability.circuit_breaker import breaker
from ..reliability.retry import RetryPolicy, call_with_retry
from ..routing import router


class BudgetBlocked(Exception):
    kind = "budget"


class BudgetNeedsApproval(Exception):
    kind = "budget"

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class NoModelAvailable(Exception):
    kind = "unavailable"


@dataclass
class CallContext:
    org_id: str
    execution_id: str | None = None
    workflow_id: str | None = None
    user_id: str | None = None
    step_key: str | None = None
    agent_role: str = ""
    purpose: str = "step"
    tracer: Tracer | None = None
    parent: SpanHandle | None = None
    retry: RetryPolicy = field(default_factory=lambda: RetryPolicy(max_attempts=3))
    use_cache: bool = True
    budget_override: bool = False  # set after a human approved exceeding a budget
    mask_pii: bool = False
    recorded: dict[str, str] | None = None  # replay: prompt_hash -> recorded response (no live calls)
    fault: dict | None = None  # chaos injection (test/staging only)
    sink: object | None = None  # stream_hub.Sink: receives the answer text piece by piece (STREAM_TOKENS=true)


@dataclass
class GatewayResult:
    response: LLMResponse
    model: ModelConfig | None
    estimated_cost: float
    actual_cost: float
    priced: bool
    cached: bool
    attempts: int
    routing_reason: str = ""
    fallbacks_used: int = 0


def _replay_to_sink(sink, text: str, size: int = 24) -> None:
    """Providers that cannot stream (mock, cache, Anthropic, Gemini) still show text progressively: the finished answer is fed to the sink in small pieces."""
    for i in range(0, len(text), size):
        sink.delta(text[i:i + size])


def prompt_hash(system: str, prompt: str) -> str:
    return hashlib.sha256(f"{system}\n{prompt}".encode()).hexdigest()


def _record(ctx: CallContext, **kw) -> None:
    with db_lock, session_scope(ctx.org_id) as db:
        db.add(LLMCall(organization_id=ctx.org_id, execution_id=ctx.execution_id, workflow_id=ctx.workflow_id, user_id=ctx.user_id,
                       step_key=ctx.step_key, agent_role=ctx.agent_role, purpose=ctx.purpose, **kw))


def call_llm(ctx: CallContext, *, role: str, instructions: str, prompt: str, system: str = "", model_override: str | None = None,
             json_mode: bool = False, constraints: dict | None = None, max_tokens: int = 1024) -> GatewayResult:
    org = ctx.org_id
    if ctx.mask_pii:
        prompt, _ = mask(prompt)
    prompt = redact_secrets(prompt)  # secrets never leave the platform in prompts
    p_hash = prompt_hash(system, prompt)

    # ---- replay: serve recorded response, never hit a provider
    if ctx.recorded is not None:
        text = ctx.recorded.get(p_hash)
        if text is None:
            text = ctx.recorded.get(f"{ctx.step_key}:{role}")
        if text is None:
            raise ProviderError("invalid_response", f"no recorded response for step '{ctx.step_key}' (replay would require a live call)", "replay")
        resp = LLMResponse(text, 0, 0, "recorded", "replay")
        _record(ctx, provider="replay", model="recorded", status="cached", cached=True, prompt_hash=p_hash, prompt_text="", response_text=text)
        return GatewayResult(resp, None, 0.0, 0.0, True, True, 1, "replayed from recorded response")

    # ---- model selection
    with session_scope(org) as db:
        if model_override:
            chosen = _resolve_override(db, org, model_override)
            choice = router.RoutingChoice(chosen, [], reason=f"explicit override {model_override}")
        else:
            choice = router.select_model(db, org, role, instructions, prompt, constraints)
            router.persist_decision(db, org, ctx.execution_id, ctx.step_key, choice, constraints or {})
        chain = [m for m in ([choice.model] if choice.model else []) + choice.fallbacks if m]
        if not chain:
            raise NoModelAvailable(choice.reason)
        db.expunge_all()

    last_error: Exception | None = None
    for index, model in enumerate(chain):
        est = estimate_call_cost(model, prompt, max_tokens)
        # ---- budget enforcement (before spending)
        if not ctx.budget_override:
            with db_lock, session_scope(org) as db:
                decision = budget_mod.check(db, org, user_id=ctx.user_id, workflow_id=ctx.workflow_id, agent_role=ctx.agent_role or role,
                                            execution_id=ctx.execution_id, est_cost=est.amount)
                alt = None
                if decision.action == "downgrade":
                    alt = router.cheaper_alternative(db, org, model, role, instructions, prompt)
                    if alt is not None:
                        db.expunge(alt)
            if decision.action == "block":
                raise BudgetBlocked("; ".join(decision.reasons))
            if decision.action == "pause":
                raise BudgetNeedsApproval(decision.reasons)
            if decision.action == "downgrade":
                if alt is None:
                    raise BudgetNeedsApproval(decision.reasons + ["no cheaper valid model available"])
                model, est = alt, estimate_call_cost(alt, prompt, max_tokens)
        model_key = f"{model.provider}/{model.model_name}"

        # ---- cache
        if ctx.use_cache and not json_mode and ctx.purpose == "step":
            with db_lock, session_scope(org) as db:
                entry, kind = cache_mod.lookup(db, org, model_key, role, prompt)
                hit = (entry.response_text, entry.input_tokens, entry.output_tokens, kind) if entry else None
            if hit:
                resp = LLMResponse(hit[0], hit[1], hit[2], model.model_name, model.provider, 0)
                if ctx.sink is not None:
                    _replay_to_sink(ctx.sink, hit[0])
                _record(ctx, provider=model.provider, model=model.model_name, model_config_id=model.id, input_tokens=hit[1], output_tokens=hit[2], estimated_cost=0.0,
                        actual_cost=0.0, priced=True, latency_ms=0, status="cached", cached=True, prompt_hash=p_hash, prompt_text=prompt, response_text=hit[0])
                return GatewayResult(resp, model, 0.0, 0.0, True, True, 1, f"{choice.reason}; {hit[3]} cache hit", index)

        if not router.within_rate_limit(model):
            last_error = ProviderError("rate_limit", f"local rate limit for {model_key}", model.provider)
            continue
        # ---- provider call with retry + breaker
        with session_scope(org) as db:
            provider = get_provider(model.provider, org, db)
        if ctx.fault and ctx.fault.get("llm"):
            from ..intelligence.chaos import ChaosProvider

            provider = ChaosProvider(provider, ctx.fault)
        timeout = get_settings().provider_timeout_seconds
        attempts = {"n": 0}

        def attempt_fn(attempt: int, _model=model, _provider=provider, _key=model_key, index=index) -> LLMResponse:
            attempts["n"] = attempt
            if not breaker.allow(_key):
                raise ProviderError("unavailable", f"circuit open for {_key}", _model.provider)
            span_cm = ctx.tracer.span(f"llm:{_key}", "llm", ctx.parent, model=_key, attempt=attempt) if ctx.tracer else None
            span = span_cm.__enter__() if span_cm else None
            t0 = time.perf_counter()
            try:
                request = LLMRequest(prompt=prompt, system=system, role=role, model=_model.model_name, json_mode=json_mode, timeout=timeout, max_tokens=max_tokens)
                sink = ctx.sink
                if sink is not None and (attempt > 1 or index > 0):
                    sink.reset()  # a retry or fallback starts the text over: the UI clears what it showed for this step
                if sink is not None and getattr(_provider, "supports_streaming", False):
                    resp = _provider.generate(request, on_delta=sink.delta)
                else:
                    resp = _provider.generate(request)
                    if sink is not None:
                        _replay_to_sink(sink, resp.text)
                breaker.success(_key)
                if span:
                    span.set(input_tokens=resp.input_tokens, output_tokens=resp.output_tokens)
                return resp
            except ProviderError as exc:
                if exc.kind != "bad_request":
                    breaker.failure(_key)
                if span:
                    span.fail(f"{exc.kind}: {exc}")
                raise
            finally:
                metrics.LLM_LATENCY.labels(_model.provider, _model.model_name).observe(time.perf_counter() - t0)
                if span_cm:
                    span_cm.__exit__(None, None, None)

        def on_error(attempt: int, exc: BaseException, _model=model, _key=model_key, _prompt=prompt) -> None:
            kind = getattr(exc, "kind", "unknown")
            metrics.LLM_REQUESTS.labels(_model.provider, _model.model_name, "error").inc()
            metrics.RETRIES.labels(kind).inc()
            if kind == "timeout":
                metrics.TIMEOUTS.inc()
            _record(ctx, provider=_model.provider, model=_model.model_name, model_config_id=_model.id, estimated_cost=est.amount, status="error", error_kind=kind,
                    error_message=redact_secrets(str(exc))[:500], attempt=attempt, priced=est.priced, prompt_hash=p_hash)

        try:
            t_start = time.perf_counter()
            resp = call_with_retry(attempt_fn, ctx.retry, lambda e: isinstance(e, ProviderError) and e.retryable, on_error)
        except ProviderError as exc:
            last_error = exc
            continue  # fallback to the next model in the chain
        latency = resp.latency_ms or int((time.perf_counter() - t_start) * 1000)
        cost = compute_cost(model, resp.input_tokens, resp.output_tokens)
        _record(ctx, provider=model.provider, model=model.model_name, model_config_id=model.id, input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                estimated_cost=est.amount, actual_cost=cost.amount, priced=cost.priced, latency_ms=latency, status="ok", attempt=attempts["n"],
                prompt_hash=p_hash, prompt_text=prompt, response_text=resp.text)
        metrics.LLM_REQUESTS.labels(model.provider, model.model_name, "ok").inc()
        metrics.TOKENS.labels("input", model.model_name).inc(resp.input_tokens)
        metrics.TOKENS.labels("output", model.model_name).inc(resp.output_tokens)
        if cost.amount:
            metrics.COST.labels(model.model_name).inc(cost.amount)
        if ctx.use_cache and not json_mode and ctx.purpose == "step":
            with db_lock, session_scope(org) as db:
                cache_mod.store(db, org, model_key, role, prompt, resp.text, resp.input_tokens, resp.output_tokens)
        return GatewayResult(resp, model, est.amount, cost.amount, cost.priced, False, attempts["n"], choice.reason, index)
    if last_error:
        raise last_error
    raise NoModelAvailable(choice.reason)


def _resolve_override(db, org: str, ref: str) -> ModelConfig | None:
    from sqlalchemy import select

    by_id = db.get(ModelConfig, ref)
    if by_id and by_id.organization_id == org:
        return by_id
    provider, _, name = ref.partition("/")
    return db.scalar(select(ModelConfig).where(ModelConfig.organization_id == org, ModelConfig.provider == provider, ModelConfig.model_name == name))