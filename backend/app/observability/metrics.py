"""Prometheus metrics (process-local). Exposed at /metrics."""
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

registry = CollectorRegistry()
_LAT = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120)

LLM_REQUESTS = Counter("agentops_llm_requests_total", "LLM requests", ["provider", "model", "status"], registry=registry)
LLM_LATENCY = Histogram("agentops_llm_latency_seconds", "LLM latency", ["provider", "model"], buckets=_LAT, registry=registry)
TOKENS = Counter("agentops_tokens_total", "Tokens", ["direction", "model"], registry=registry)
COST = Counter("agentops_cost_usd_total", "Actual priced cost in USD", ["model"], registry=registry)
EXECUTIONS = Counter("agentops_executions_total", "Workflow executions by terminal status", ["status"], registry=registry)
EXEC_LATENCY = Histogram("agentops_execution_duration_seconds", "Workflow duration", buckets=_LAT, registry=registry)
STEP_LATENCY = Histogram("agentops_step_duration_seconds", "Agent step duration", ["role"], buckets=_LAT, registry=registry)
TOOL_CALLS = Counter("agentops_tool_calls_total", "Tool calls", ["tool", "status"], registry=registry)
RETRIES = Counter("agentops_retries_total", "Retries", ["kind"], registry=registry)
TIMEOUTS = Counter("agentops_timeouts_total", "Timeouts", registry=registry)
QUEUE_TIME = Histogram("agentops_queue_seconds", "Time from queued to started", buckets=_LAT, registry=registry)
IN_FLIGHT = Gauge("agentops_executions_in_flight", "Executions currently running", registry=registry)
SECURITY_EVENTS = Counter("agentops_security_events_total", "Guardrail events", ["kind"], registry=registry)
HTTP_REQUESTS = Counter("agentops_http_requests_total", "HTTP requests", ["method", "status"], registry=registry)
HTTP_LATENCY = Histogram("agentops_http_latency_seconds", "HTTP latency", buckets=_LAT, registry=registry)


def render() -> bytes:
    return generate_latest(registry)
