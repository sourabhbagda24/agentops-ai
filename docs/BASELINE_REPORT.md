# Baseline report (state of the repository as of this build)

Facts below were read from the code or measured by running it; where something is only written but never run, it says so.
"Verified" = an automated test passes. "Implemented" = code exists, never exercised against the real external service.

## 1. Architecture
FastAPI API → service layer → LangGraph execution engine → provider gateway → provider adapters, with a relational store (SQLite dev / PostgreSQL prod), optional Redis (rate limits, Celery broker) and a React/Vite dashboard served as static files. Details and diagrams: `docs/architecture.md`.
Size: ~8.8k lines of Python in `backend/app`, 57 tables, 128 paths / 154 operations, 15 frontend pages.

## 2. API routes (154 operations)
authentication 6 · organization 9 · agents 8 · workflows 20 · models-cost 19 · governance 33 · evaluation 22 · intelligence 29 · observability 6 · system 2.
Full list: open `/docs` (Swagger) on a running server; it is generated from the code, so it cannot drift.

## 3. Database schema
57 tables (`models.py`, `models_platform.py`). Every tenant table has `organization_id`. Migrations: `0001` schema, `0002` PostgreSQL RLS, `0003` chunk embeddings.
Verified on PostgreSQL 16: empty-DB migration, 0001→head upgrade with data, downgrade/re-upgrade, `alembic check` (models == migrations), schema-drift detection, backup/restore.

## 4. Authentication / RBAC
JWT access + refresh, `token_version` revocation on logout, account lockout, hashed API keys (`aop_<prefix>_<secret>`, shown once), invitations, roles viewer < member < developer < admin < owner mapped to permissions (`security.py`). Cannot invite owner. Provider keys encrypted at rest (Fernet). All of this is Verified (`tests/test_security.py`).

## 5. Orchestration lifecycle
create (idempotency key) → queue (inline / thread / celery) → LangGraph run (parallel branches, conditional steps, bounded reviewer→writer revise loop) → delta checkpoint per step → finalize (evaluation, cost, usage). Pause / resume / cancel, approvals (step / tool / budget), crash recovery by stale heartbeat. Verified with the mock provider (`tests/test_engine.py`).

## 6. LLM provider behaviour
Adapters: mock, OpenAI-compatible (OpenAI, Groq), Anthropic, Gemini. Gateway adds routing, budget checks, exact + conservative semantic cache, bounded retry, circuit breaker, fallback chain, usage accounting. **Adapters are tested against mocked HTTP only; no live vendor call has been verified.** Unpriced models are flagged, never given a guessed cost.

## 7. Tool security
Deny-by-default tool policy; approval gating for side-effect tools; `send_email` only writes to an outbox; `web_fetch` has SSRF protection and a domain allowlist; SQL tool is read-only; Python tool runs through an AST allowlist plus rlimits. **The sandbox is not a hardened security boundary** (no container/seccomp isolation) and must not run untrusted code in production.

## 8. Evaluation behaviour
Lexical-overlap proxy metrics (faithfulness, groundedness, relevancy, correctness, tool accuracy…), versioned datasets, runs, regression compare, quality gates that block promotion, A/B experiments with bootstrap CI, human review stored separately. LLM-judge and RAGAS adapters need a live provider / extra package. **Proxy metrics are good for trends, weak as absolute quality.**

## 9. Observability
DB-persisted spans (trace waterfall), LLM-call and tool-call tables, JSON logs with correlation IDs and secret redaction, Prometheus `/metrics`, `/healthz`, `/readyz` (DB + Redis), optional OpenTelemetry export (no collector tested).

## 10. Frontend
15 pages: Overview (with one-click demo), Agents, Workflows (graph builder), Executions (live SSE, trace, diagnosis), Evaluation, Models, Cost, Observability, Security, Approvals, Business, Knowledge, Lab (benchmark/simulation/chaos), Settings. `tsc --noEmit` and `vite build` pass. **Not click-tested in a browser by me.**

## 11. Tests (all passing at the time of writing)
- 75 unit/API tests on SQLite and on PostgreSQL (same suite): API, engine, security, evaluation, retrieval, billing, resilience.
- 26 integration tests: 24 PostgreSQL 16 (migrations, RLS, transactions, backup/restore, drift) + 2 Redis.
- `ruff` clean (Python 3.11 target), TypeScript strict typecheck clean.

## 12. Mocked / unverified
Live LLM providers · Docker/Compose images · Celery worker process · OTel collector · Stripe (signature + event handling tested, no live call) · OpenAI embeddings · Neo4j sync · OCR/vision/audio · RAGAS · browser behaviour of the UI · load/performance numbers.

## 13. Bugs found and fixed while building (for the record)
1. Final evaluation graded answers against the agents' own outputs (circular) → inflated faithfulness. Removed.
2. A metric with no evidence was *skipped*, so an ungrounded answer could outscore a grounded one. Now 0 when retrieval was expected and found nothing.
3. Quality gate did not block promotion when no evaluation existed. Fixed.
4. Approval API returned a stale execution status. Fixed.
5. Hybrid search labelled itself "hybrid" with no vector match. Fixed.
6. `numpy==2.5.3` pin broke installs on Python 3.11. Relaxed to `>=1.26,<3`.
7. DB pool exhaustion / lost connection returned an opaque 500. Now 503 + `Retry-After`.
8. Thread mode (no Celery beat) had no recovery loop, so interrupted executions stayed `running` forever after a restart. Added an in-process recovery loop plus an in-flight guard against double-starting a live run.

## 14. Known open issues / risks
- **Two workers could claim the same stale execution** (heartbeat guard only; no lease / `SKIP LOCKED`). Fine for one worker, fix before scaling out.
- Circuit-breaker and in-memory cache state are per-process.
- Router quality scores are priors/assumptions until real evaluations exist; a priced live model can lose to a free mock model, so disable mock models when testing live.
- Default `local` embeddings are hashed n-grams (lexical). Search scores are on different scales for BM25-only (raw) vs hybrid (RRF).
- Chunking is by words and can split a sentence; tables are flattened to text.
- RLS is opt-in (`ENABLE_RLS=true`) and is bypassed by superusers/owners.
- Sandbox is not a hardened boundary.
- Integration CI job is written but has not run on GitHub.

## 15. Files that matter for the next change
`orchestration/engine.py` and `service.py` (worker lease), `routing/router.py` (calibration), `tools/builtin.py` (chunking/retrieval), `evaluation/metrics.py` (judge), `providers/http_adapters.py` (first live run), `tests/integration/` (extend for new tables).

## 16. Recommended order
1. Run `scripts/live_benchmark.py` on a real model; fix whatever the first live run breaks.
2. Worker lease before running more than one worker.
3. Browser click-test of every page; fix UI issues.
4. Load test (k6/locust) on the execute endpoint with the mock provider to find the DB/API limits.
5. Calibrated LLM judge to replace proxy metrics for gates.