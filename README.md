# AgentOps AI

**A multi-agent platform with the operations layer built in: orchestration, evaluation, observability, cost control, security and RAG, in one deployable app.**

Most agent demos stop at "the agents ran". AgentOps AI is about everything that has to be true before you would let agents run for a team: every run is traced and priced, every model call goes through a budget and routing gateway, outputs are scored, risky actions need approval, tenants are isolated, and a crashed worker does not lose work.

> Stack: FastAPI · SQLAlchemy 2 · Alembic · PostgreSQL (RLS) · LangGraph · React + TypeScript (Vite) · Docker · Render

<!-- Add 3-4 screenshots to docs/img/ and uncomment:
![Overview](docs/img/overview.png)
![Execution trace](docs/img/trace.png)
![RAG Eval](docs/img/rag-eval.png)
-->

---

## What it does

### Orchestration
- Workflows are graphs of agent steps (sequential or with dependencies, conditions, revisions, per-step retries and timeouts) run on a **LangGraph** engine.
- **Crash recovery**: delta checkpoints plus a heartbeat; an interrupted run resumes from the last finished step instead of starting over.
- **Execution leases**: a worker must own an execution before running it, so several workers can share one database without running the same job twice.
- **Human approval** steps, pause / resume / cancel, retry and retry-with-fallback, idempotency keys, replay of recorded runs.
- Run modes: thread, inline or Celery. Optional token streaming to the UI over SSE.

### LLM gateway and cost control
Every model call goes through one gateway:
- **Routing** by task tier and cost/quality, with **fallback chain**, retry with backoff and a **circuit breaker**.
- **Cascade**: try the cheap model first, escalate only if the answer fails a check.
- **Exact and semantic cache**; prompt trimming between steps.
- **Budgets** per organisation / workflow / user with actions `block`, `pause` (approval) or `downgrade`.
- Unpriced or mock models are reported as unpriced; **cost is never guessed**.
- Cost report by model, workflow and agent.

### Evaluation
- Versioned datasets, evaluation runs, regression compare and **quality gates** that can block a release.
- Lexical-proxy metrics (stated as such in the UI) plus an optional **LLM judge on live runs** (`JUDGE_ON_RUNS`), blended with the lexical score. A mock judge is recorded but never moves a score; a judge failure never fails a run.
- Human feedback on any run.

### RAG
- Upload PDFs / text; section-aware chunking with `[file > heading]` prefixes, page-footer removal.
- **Hybrid search**: BM25 + embeddings (local hashed or Gemini `gemini-embedding-001`) fused with RRF.
- **Ask documents**: numbered sources, citations, and a deliberate *"I could not find this in your documents"* when the answer is not there.
- **RAG Eval**: Hit, Recall, Precision, MRR, nDCG per question set, answer-level checks (answered / cited the right chunk / refused correctly), runs saved to Traces and comparable before vs after on the same question set.
- Optional, off by default and measurable from the UI: **query rewrite**, **heuristic or LLM reranker**, and a free **chunk-size tuner**.

### Observability
- Per-run trace (spans, events, LLM calls, tool calls), diagnosis, structured JSON logs with correlation ids.
- Latency percentiles (p50 / p90 / p95 / p99), error rates, per-model performance.
- **Traces ingest API + Python SDK** (`sdk/agentops_sdk`) so other apps can send traces here.
- In-app alerts (budget threshold / exceeded, SLA, failure, drift), optional **e-mail alerts** and a manual **"Email this run"** button. Prometheus / OpenTelemetry hooks are included in the code.

### Security and governance
- Multi-tenant with **PostgreSQL row-level security**; roles `viewer < member < developer < admin < owner`; API keys (`aop_...`); invitations.
- **Guardrails**: prompt-injection scanner, PII and secret redaction, tool policy, AST-allowlisted sandbox with resource limits.
- Rate limiting, audit log, plans and usage limits, Stripe billing with signed webhooks.

---

## Architecture

```mermaid
flowchart LR
  UI[React dashboard] -->|REST / SSE| API[FastAPI]
  SDK[Python SDK] -->|traces| API
  API --> SVC[Execution service + lease]
  SVC --> ENG[LangGraph engine]
  ENG --> GW[LLM gateway]
  GW --> RT[Routing / budgets / cache / cascade]
  RT --> P1[Groq]
  RT --> P2[Gemini]
  RT --> P3[Other providers]
  ENG --> TOOLS[Tools: RAG search, sandbox, ...]
  TOOLS --> VS[(Chunks + embeddings)]
  API --> DB[(PostgreSQL / SQLite)]
  ENG --> DB
  API --> OBS[Traces / metrics / alerts]
```

More detail in [`docs/architecture.md`](docs/architecture.md) and [`docs/DESIGN_DECISIONS.md`](docs/DESIGN_DECISIONS.md).

```
backend/app/
  api/            REST routers (platform, evaluation, rag, traces, cost, ...)
  orchestration/  engine, gateway, lease, cascade, stream hub, service
  providers/      Groq / Gemini / OpenAI-compatible adapters, pricing, mock
  routing/        model routing
  cost/           budgets, cache
  evaluation/     metrics, judge, live judge, RAG eval, datasets, regression
  guardrails/     injection, redaction, crypto, validation
  intelligence/   replay, simulation, chaos, drift, diagnosis, experiments
  observability/  tracer, stats, metrics, OpenTelemetry
  tools/          retrieval, embeddings, rerank, sandbox, builtin tools
frontend/         React + TypeScript dashboard
migrations/       Alembic (0001 schema, 0002 RLS, 0003 embeddings, 0004 traces, 0005 leases)
loadtest/         Locust scripts + seeding
sdk/              agentops_sdk (traces client)
tests/            unit + integration tests
```

---

## Quick start (local)

Requirements: Python 3.11, Node 18+, Docker (for PostgreSQL, optional).

```bash
git clone https://github.com/<you>/agentops-ai.git
cd agentops-ai
python -m venv .venv
# Windows: .venv\Scripts\Activate.ps1      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then edit it
```

Minimum `.env` (SQLite works out of the box; PostgreSQL is recommended for anything beyond a demo):

```
SECRET_KEY=change-me-to-a-long-random-string-at-least-32-chars
GROQ_API_KEY=...            # free key from console.groq.com
GEMINI_API_KEY=...          # optional, for Gemini embeddings
EMBEDDING_BACKEND=gemini    # or leave default (local hashed embeddings)
```

**PostgreSQL (optional but recommended)**

```bash
docker run --name agentops-pg -e POSTGRES_USER=agentops -e POSTGRES_PASSWORD=agentops -e POSTGRES_DB=agentops -p 5432:5432 -d postgres:16
# in .env:
# DATABASE_URL=postgresql+psycopg://agentops:agentops@localhost:5432/agentops
# AUTO_CREATE_TABLES=false
alembic upgrade head
```

**Run the backend** (from the project root)

```powershell
# Windows PowerShell
$env:PYTHONPATH="backend"
uvicorn app.main:app --app-dir backend --port 8000
```
```bash
# macOS / Linux
PYTHONPATH=backend uvicorn app.main:app --app-dir backend --port 8000
```

**Run the frontend**

```bash
cd frontend
npm install
npm run dev        # http://localhost:3000
```

Then: register an account → **Models** → enable a Groq model (e.g. `openai/gpt-oss-120b`) → **Run demo**. A guided walkthrough is in [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md).

---

## Configuration

All settings are environment variables (see `.env.example` and `backend/app/config.py`).

| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | SQLite or PostgreSQL URL | SQLite file |
| `SECRET_KEY` | JWT signing; **keep stable** | required in production |
| `EXECUTION_MODE` | `thread`, `inline`, `celery` | `thread` |
| `GROQ_API_KEY`, `GEMINI_API_KEY` | model / embedding providers | empty |
| `EMBEDDING_BACKEND` | `local` or `gemini` | `local` |
| `ENABLE_RLS` | PostgreSQL row-level security | `false` |
| `LEASE_SECONDS` | execution lease length | `60` |
| `STREAM_TOKENS` | stream tokens to the UI | `false` |
| `JUDGE_ON_RUNS`, `JUDGE_SAMPLE_RATE` | LLM judge on live runs | `false`, `1.0` |
| `RERANKER` | `none` / `heuristic` / `llm` | `none` |
| `QUERY_REWRITE`, `RAG_LLM_MODEL` | LLM query rewrite; force e.g. `groq/<model>` | `false`, empty |
| `ALERT_EMAIL_ENABLED`, `ALERT_EMAIL_TO` | e-mail alerts | `false`, empty |
| `EMAIL_API_PROVIDER`, `EMAIL_API_KEY`, `SMTP_FROM` | e-mail over HTTPS (`resend` / `brevo`) | empty |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | e-mail over SMTP | empty |
| `APP_BASE_URL` | links inside e-mails | `http://localhost:3000` |

---

## Testing

```bash
python -m pytest tests -q --ignore=tests/integration      # unit + API tests, no external services
python -m pytest tests/integration -q                     # needs PostgreSQL / Redis (see tests/integration/conftest.py)
```

The test suite forces real API keys, e-mail and opt-in features off, so it does not depend on your `.env`.

**Load testing** (Locust, with a UI page and a "prepare for Locust" helper): see [`docs/LOAD_TEST.md`](docs/LOAD_TEST.md). On PostgreSQL the app handled 100 concurrent users with 0 failures; it starts failing around 200 users because of the default connection pool (10 + 20). On SQLite it does not hold up beyond a handful of users, which is why PostgreSQL is the recommended database.

---

## Deploy to Render

`render.yaml` is a Blueprint: one web service (API + built dashboard, Docker) and one managed PostgreSQL.

1. Push this repo to GitHub.
2. Render dashboard → **New → Blueprint** → select the repo.
3. Fill the `sync: false` variables (`GROQ_API_KEY`, `GEMINI_API_KEY`, and optionally the e-mail ones).
4. Apply. Migrations run on start (`RUN_MIGRATIONS=true`).

Free-tier notes: the service sleeps after about 15 minutes idle (first request takes 30-60 s), the free database is time-limited, run **one instance only** (`EXECUTION_MODE=thread`), and never change `SECRET_KEY` after the first deploy. More in [`docs/DEPLOY_RENDER.md`](docs/DEPLOY_RENDER.md).

---

## Honest limitations

This is a portfolio-grade project built to show production practices, not a hardened product.

- The code sandbox is an AST allowlist plus resource limits, **not** container-level isolation.
- Evaluation scores are lexical proxies, optionally blended with an LLM judge; auto-generated RAG questions are easier than hand-written ones and can flatter the numbers.
- The reranker and query rewrite are optional because they did not show a clear gain on the sample document; measure them on your own data in **RAG Eval**.
- Invitations do not send e-mail yet; alerts and "Email this run" do (free Resend delivers only to your own address).
- Token streaming is real only for OpenAI-compatible providers (Groq); other providers replay the finished text in chunks.
- No real production traffic has run on it.

---

## License

Add your license here (e.g. MIT).
