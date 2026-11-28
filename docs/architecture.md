# Architecture

## Layers
```mermaid
flowchart LR
  UI[React dashboard] -->|REST + SSE| API[FastAPI<br/>auth, RBAC, rate limit, audit]
  API --> SVC[Execution service<br/>create, dispatch, pause, recover]
  SVC -->|inline / thread| ENG
  SVC -->|celery| Q[(Redis broker)] --> W[Celery worker] --> ENG
  ENG[LangGraph engine<br/>DAG, parallel, conditions, revise loop] --> GW[Provider gateway]
  ENG --> TOOLS[Tool executor<br/>policy, approvals, sandbox]
  GW --> ROUTE[Router] & BUD[Budget + cache] & REL[Retry / breaker / fallback]
  REL --> P1[mock] & P2[OpenAI / Groq] & P3[Anthropic] & P4[Gemini]
  API & ENG & GW --> DB[(PostgreSQL / SQLite)]
  API --> M[/metrics, logs, OTel/]
```

## One execution, step by step
1. `POST /workflows/{id}/execute` → `create_execution` (idempotency key checked) → status `queued`.
2. Dispatch inline, in a thread, or via Celery. Engine sets `running`, refreshes `heartbeat_at`.
3. Each step: resolve agent spec (canary-aware) → guardrails (injection scan, redaction) → tools (policy, approval) → `call_llm` (route → budget → cache → retry/breaker/fallback → record `LLMCall` + usage) → `Span` + `ExecutionEvent` → **delta checkpoint**.
4. Reviewer may send the writer back (bounded by `max_revisions`).
5. Finalize: evaluation, totals, status `succeeded` / `failed` / `awaiting_approval`.
6. Crash: heartbeat goes stale → `recover_interrupted` replays checkpoints and continues.

## Core data model (simplified)
```mermaid
erDiagram
  ORGANIZATION ||--o{ USER : has
  ORGANIZATION ||--o{ AGENT : owns
  ORGANIZATION ||--o{ WORKFLOW : owns
  AGENT ||--o{ AGENT_VERSION : versions
  WORKFLOW ||--o{ WORKFLOW_STEP : contains
  WORKFLOW ||--o{ WORKFLOW_EXECUTION : runs
  WORKFLOW_EXECUTION ||--o{ EXECUTION_EVENT : emits
  WORKFLOW_EXECUTION ||--o{ EXECUTION_CHECKPOINT : checkpoints
  WORKFLOW_EXECUTION ||--o{ LLM_CALL : makes
  WORKFLOW_EXECUTION ||--o{ TOOL_CALL : makes
  WORKFLOW_EXECUTION ||--o{ SPAN : traces
  WORKFLOW_EXECUTION ||--o| EVALUATION_RESULT : scored_by
  WORKFLOW_EXECUTION ||--o{ APPROVAL_REQUEST : may_need
  EVAL_DATASET ||--o{ EVAL_DATASET_VERSION : versions
  EVAL_DATASET_VERSION ||--o{ EVAL_TEST_CASE : holds
  EVAL_DATASET ||--o{ EVAL_RUN : evaluated_in
  EVAL_RUN ||--o{ EVAL_CASE_RESULT : produces
  DOCUMENT ||--o{ DOCUMENT_CHUNK : split_into
```
Every table above also carries `organization_id` (tenant key). 57 tables in total; see `models.py` / `models_platform.py`.

## Tenant isolation
Layer 1: every query filters by the caller's organization. Layer 2 (optional): PostgreSQL RLS keyed on a transaction-local `app.current_org` setting; no setting → zero rows. The API must connect as a non-owner role (owners and superusers bypass RLS).

## Deployment
`docker-compose.yml`: api, worker, beat, postgres, redis (+ prometheus, grafana profile). `Dockerfile`: multi-stage, builds the frontend, non-root runtime. Migrations: `alembic upgrade head`. Production start-up fails fast on a default secret, SQLite, wildcard CORS, or celery without Redis (`config.validate_for_runtime`). Docker/Compose have not been run in the environment this was built in.