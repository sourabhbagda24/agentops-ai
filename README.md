# AgentOps AI

AgentOps AI is an evidence-first operating layer for autonomous AI work. This repository is the Phase 1 MVP vertical slice: a FastAPI backend, React dashboard, organization-scoped persistence, five deterministic agents, bounded workflow execution, evaluation, token/cost accounting, and traceable execution history.

## What is implemented in this phase

The runnable slice includes registration and login, signed bearer tokens, organization-scoped agent and workflow records, the Planner/Researcher/Analyst/Writer/Reviewer roles, synchronous workflow execution, persisted agent events, deterministic evaluation, actual overview metrics, Docker Compose with PostgreSQL, and automated API tests.

The dashboard is not a static mock: metrics, agents, workflows, and execution history are loaded from the backend. The local provider has zero estimated cost and exists so verification does not require paid credentials. New registrations automatically receive the five built-in agents and a runnable five-step demo workflow.

## What is not yet implemented

Redis workers, versioned Alembic migrations, real LLM provider adapters, LangGraph checkpointing, OpenTelemetry exporters, Prometheus/Grafana, advanced RBAC/policy management, human approval policies, replay, benchmarking, A/B testing, drift monitoring, chaos testing, knowledge graph, multimodal pipelines, billing, marketplace, and enterprise compliance workflows are explicitly deferred. They must not be treated as complete.

## Local run

```bash
cp .env.example .env
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=backend uvicorn app.main:app --reload --port 8000
```

In a second shell:

```bash
cd frontend
npm install
npm run dev
```

Open the Vite preview at `http://localhost:3000`. Register a workspace, create a workflow through the API, then launch it from the dashboard. The API docs are available at `http://localhost:8000/docs`.

### Create the demo workflow

```bash
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"operator@example.com","password":"operator123","organization_name":"Northstar Operations"}'
```

Use the returned bearer token to call `POST /api/v1/workflows` with a five-step payload. The dashboard will then show it under Workflows and Overview.

## Docker run

```bash
docker compose up --build
```

The app listens on `http://localhost:3000` and uses the PostgreSQL service. Docker is optional for the Phase 1 test suite; the default local test adapter is isolated SQLite.

## Verification commands

```bash
PYTHONPATH=backend python -m compileall backend
PYTHONPATH=backend pytest -q
cd frontend && npm run typecheck && npm run build
```

Do not call this project production-ready until the deferred features and their actual verification evidence are delivered.


## Status
See [docs/FEATURE_MATRIX.md](docs/FEATURE_MATRIX.md) for exactly what is verified vs implemented-but-unverified. Run steps: [RUN_IN_VSCODE.md](RUN_IN_VSCODE.md).
