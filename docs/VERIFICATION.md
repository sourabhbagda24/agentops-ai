# Verification log

Replaces `verification-phase1.md` (which described the original 3-test Phase-1 build).
Environment used: Linux, Python 3.13 (code also lint-checked for 3.11), PostgreSQL 16, Redis 7, Node 20. Provider: deterministic mock only.

| Check | Command | Result |
|---|---|---|
| Unit/API tests (SQLite) | `PYTHONPATH=backend:. pytest tests --ignore=tests/integration -q` | 75 passed |
| Same suite on PostgreSQL | `TEST_DATABASE_URL=postgresql+psycopg://… pytest tests --ignore=tests/integration -q` | 75 passed |
| PostgreSQL integration | `TEST_PG_ADMIN_URL=postgresql+psycopg://…/postgres PG_RESTART_CMD="…" pytest tests/integration -q` | 24 passed |
| Redis integration | `TEST_REDIS_URL=redis://localhost:6379/15 pytest tests/integration/test_redis.py -q` | 2 passed |
| Migrations | `alembic upgrade head` then `alembic check` (SQLite and PostgreSQL) | clean, no drift |
| Lint | `ruff check backend tests migrations scripts` | clean (py311 target) |
| Frontend | `npx tsc --noEmit && npm run build` | clean, build OK |
| Dependency pins | `pip install --dry-run --python-version 3.11 -r requirements.txt` | all resolve |
| Benchmark script | `scripts/live_benchmark.py` against local server | runs; flags mock output |

## Not verified (do these yourself)
Live LLM calls · Docker/Compose · Celery worker · browser click-through · OpenTelemetry collector · Stripe · load test.
Run `scripts/live_benchmark.py` with a real provider key and keep its `docs/BENCHMARK_RESULTS.md` output as evidence.