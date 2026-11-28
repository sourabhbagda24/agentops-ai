# Feature completion matrix (honest status)

Legend — **Verified**: automated tests pass in this build (SQLite, mock provider). **Implemented**: code exists, not exercised against the real external service. **Planned**: not built.

| Area | Status | Notes |
|---|---|---|
| Auth: register/login/refresh/logout, JWT + token_version revocation, lockout | Verified | tests/test_security.py |
| RBAC (viewer<member<developer<admin<owner), invitations, API keys (hashed) | Verified | |
| Tenant isolation (org_id on every tenant table, API level) | Verified | |
| PostgreSQL RLS (fail-closed, WITH CHECK, worker bypass flag, no leak across pooled txns) | Verified on PostgreSQL 16 | tests/integration/test_postgres_rls.py; owner/superuser bypass RLS, so run the API as a non-owner role |
| PostgreSQL migrations: empty DB, 0001→head upgrade with data, downgrade, idempotent, `alembic check`, schema-drift detection | Verified on PostgreSQL 16 | tests/integration/ |
| Transactions: rollback, row-lock concurrency, deadlock + serialization retry (`db_retry.py`), pool exhaustion | Verified on PostgreSQL 16 | |
| Backup/restore (pg_dump/pg_restore) and data surviving a server restart | Verified on PostgreSQL 16 | |
| Main test suite on PostgreSQL | Verified | same suite passes on SQLite and PostgreSQL |
| Redis rate limiter shared across replicas | Verified against local Redis | tests/integration/test_redis.py |
| Hybrid retrieval (BM25 + embeddings, RRF fusion, similarity floor, BM25 fallback) | Verified | default `local` embeddings are hashed n-grams (lexical, not deep semantic); `openai` embeddings Implemented, no live call |
| Section-aware chunking: each chunk starts with `[file name > nearest heading]`, a heading starts a new chunk, sentence/line boundaries kept; configurable auto-retrieval depth (`RETRIEVAL_TOP_K`, default 8) | Verified | tests/test_retrieval.py; on the test pricing PDF every section is its own chunk and the 'Enterprise 129' row sits under '2. Contoso Insights'. Headings are only recognised when unmistakable (numbered, `#`, ALL CAPS, `Title:`), so PDFs with plain unnumbered headings get only the file-name prefix. Documents uploaded before this change must be re-uploaded. Not proof that no wrong answer can occur: the LLM can still misread a correct chunk |
| Completion e-mail (per-workflow `notify_email`, SMTP, once per run, never breaks the run) | Verified with a stubbed SMTP sender | tests/test_notifications.py; **no real mail server contacted by me**; mail contains the result text, so do not enable it on confidential workflows |
| External trace ingestion (LangSmith-style): `POST /api/v1/traces/ingest`, Traces page, feedback, secret redaction, idempotent, cost from org model prices (unpriced stays null), RLS on new tables | Verified on SQLite and PostgreSQL 16 | tests/test_traces.py, migration 0004 |
| Live LLM-as-judge on real runs (`JUDGE_ON_RUNS`, sample rate, own cost line; a mock judge or a failed/garbled judgement never changes the score) | Verified with a stub judge model | tests/test_live_judge.py; **not run against a live Groq/OpenAI judge by me**; judge scores are model opinions, not ground truth |
| Execution lease (atomic compare-and-set claim, background renewal, takeover after expiry, a worker that lost its lease stops) | Verified on SQLite and PostgreSQL 16 (16 racing connections: exactly one winner) | tests/test_lease.py, tests/integration/test_lease_postgres.py, migration 0005; multi-instance run on a real host not tested |
| Streaming: SSE of step events (always) and token-by-token text (`STREAM_TOKENS=true`), provider streaming for OpenAI-compatible APIs incl. Groq, reset on retry/fallback, bounded buffer, live text on the Executions page | Verified with mock provider and a mocked HTTP transport | tests/test_streaming.py; **no live vendor stream tested**; token text only in inline/thread mode (in-process hub), not with Celery workers |
| Reranker (`RERANKER=heuristic`, opt-in) | Implemented, **no measured gain** | tests/test_rerank.py; scripts/rerank_eval.py on 12 questions: top-1 11/12 with and without it. A cross-encoder was not built. The case that motivated it (chunk without the company name) is a chunk-context problem it cannot fix |
| Load test (Locust: `loadtest/`, `docs/LOAD_TEST.md`) | Run once on a 2-core box with mock models | 0 failures up to 100 virtual users on a mixed API workload (83 req/s, p95 450 ms). Found and fixed an N+1 / empty-lists bug in `/metrics/overview`. Workflow runs slowed to ~25 s p50 at 100 users (single-process limit). Not tested: real LLM, several instances, Celery, soak, other hardware |
| Python SDK (`sdk/agentops_sdk`: `@ops.trace`, `ops.span`, `wrap_openai`, background batching, never raises into the host app) | Verified against the API with a stub transport | no PyPI release; OpenAI/Groq wrapper not run against a live provider; no streaming support |
| Agents, versions, canary/production promotion | Verified | |
| Workflow DAG engine (LangGraph): parallel, conditions, bounded revise loop | Verified | tests/test_engine.py |
| Approvals (step/tool/budget), pause/resume/cancel, crash recovery, idempotency | Verified | |
| Retries, circuit breaker, fallback chain, dead-letter | Verified | |
| Routing (quality-weighted, tier floors, never "cheapest by default") | Verified | quality priors are assumptions until measured |
| Budgets (block/pause/downgrade), cache, unpriced-model flag | Verified | |
| Guardrails: injection heuristics, PII/secret redaction, tool policy, SSRF-safe fetch, sandbox | Verified | sandbox is **not** a hardened security boundary |
| Observability: spans/waterfall, logs, Prometheus, JSON logs | Verified | OTel export Implemented (no collector tested) |
| Evaluation: lexical-proxy metrics, datasets (versioned), runs, regression compare, quality gates block promotion | Verified | metrics are token-overlap proxies, not ground truth |
| RAGAS adapter (offline dataset evaluation) | Implemented | needs `ragas` install and a live provider |
| Experiments (A/B bootstrap CI), prompt versions, human review | Verified | |
| Benchmark, simulation (labelled synthetic), chaos (blocked in prod), drift, diagnosis, replay, ROI/SLA/capacity | Implemented | route-level behaviour partly tested |
| Documents + BM25 retrieval, multimodal ingestion (text/PDF/table) | Verified | OCR/vision/audio: opt-in, not tested |
| Marketplace (approval workflow), knowledge graph from DB | Implemented | Neo4j sync untested |
| Provider adapters OpenAI/Groq/Anthropic/Gemini | Implemented | tested with mocked HTTP only, **no live call made** |
| Celery worker execution | Implemented | worker not run here; inline/thread modes verified |
| Alembic migrations 0001 (schema), 0002 (RLS) | Verified on SQLite | `alembic check`: models and migration match |
| Frontend (14 pages) | Type-checked + built | not click-tested in a browser |
| Docker/Compose, Grafana/Prometheus config, CI | Implemented | Docker unavailable here, never run |
| One-click demo (Overview → Run demo), live benchmark script, design-decision notes | Implemented | `scripts/live_benchmark.py` verified against the mock provider only; real numbers need your provider key |
| Billing: Stripe Checkout + signed webhook (HMAC verify, replay window, idempotent, plan changes only from verified webhook) | Verified with unit/API tests | **no live Stripe call made**; invoices/portal/proration not built |
| External vector DB (Qdrant/FAISS) | Planned | embeddings stored in the DB (JSON); fine for thousands of chunks, not millions |

Test totals: 75 unit/API tests + 26 PostgreSQL/Redis integration tests passing; DB pool exhaustion and lost connections return 503 with Retry-After, ruff clean, `tsc --noEmit` clean, `vite build` OK.