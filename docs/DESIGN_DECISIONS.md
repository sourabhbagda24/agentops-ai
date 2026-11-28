# Design decisions (interview notes)

Five decisions that define this project. For each: the problem, what the code does, the trade-off, how it is tested, and the honest limit.
File paths are relative to `backend/app/`. If you cannot explain a section out loud, do not claim it.

---

## 1. Durable execution: delta checkpoints + heartbeat recovery
**Problem.** An agent run is minutes long and costs money. If the worker dies after the third of five LLM steps, redoing steps 1-3 wastes money and may repeat side effects.

**What it does.** After each step the engine writes an `ExecutionCheckpoint` row holding only that step's *delta* (its output, revision counter, reviewer feedback) with an increasing `sequence` (`orchestration/engine.py: _checkpoint`). While running, the engine refreshes `heartbeat_at`. If a worker is killed (`WorkerCrash`), the execution is deliberately left `running` with a stale heartbeat. `recover_interrupted()` (`orchestration/service.py`) finds executions whose heartbeat is older than `STALE_EXECUTION_SECONDS` (default 300) and re-runs them; `load_checkpointed_state` replays the deltas in order, so finished steps are skipped.

**Why deltas, not full snapshots.** Outputs can be large; storing the whole state every step is O(n^2) in size. Replaying a handful of small rows is cheap.

**Idempotency.** `create_execution` takes an `idempotency_key` (unique per org), so a retried HTTP request returns the same execution instead of starting a second, billable one.

**Trade-offs / limits.** Recovery is at-least-once at *step* granularity: a step that was mid-flight when the worker died is run again. Steps with external side effects therefore go through the approval/outbox path (`send_email` only writes to an outbox). The 300 s default means a crash is noticed after up to five minutes; lower it if you run a frequent recovery tick.

**Tested.** `tests/test_engine.py` (crash recovery, idempotency, resume). Demo: `pytest tests/test_engine.py -k crash -s`.

---

## 2. Bounded retries, circuit breaker and fallback chain
**Problem.** Provider calls fail: timeouts, 429s, 5xx. Naive retry loops amplify an outage and can burn the budget.

**What it does.** Retry is exponential backoff with jitter and a **hard cap** (`MAX_RETRY_CAP=5`, enforced in `reliability/retry.py` regardless of what a workflow asks for). A per-provider circuit breaker (`reliability/circuit_breaker.py`: closed -> open after 5 failures -> half-open probe after 30 s) stops sending traffic to a provider that is down. When the primary is unavailable the gateway (`orchestration/gateway.py`) walks a fallback model chain. Failures that exhaust everything go to a dead-letter record instead of vanishing.

**Trade-off.** More moving parts and more places for latency to hide (retries add wall-clock time). Breaker state is per-process: with several API replicas each learns about an outage separately.

**Limit.** Provider adapters are tested against mocked HTTP only. The first live outage will teach you things the tests did not.

---

## 3. Model routing that never means "cheapest"
**Problem.** Picking the cheapest model silently lowers quality; picking the best one is expensive.

**What it does.** `routing/router.py` filters by the task's **tier floor** (a writer step cannot be routed to a `small` model), then ranks candidates by utility `0.6*quality + 0.25*cost + 0.15*latency`. Quality comes from, in order: measured evaluation scores, a configured prior, or a labelled **assumed** placeholder - the decision record says which. Models with no price are flagged *unpriced* and never given an invented cost. Every decision is stored (`RoutingDecision`) so you can audit why a model was chosen.

**Trade-off.** The weights are my judgement, not learned. A model with a very high prior can lose to a cheaper one when costs differ a lot - I hit exactly this in a test, which is why quality-prior and price need to be set together.

**Limit.** Until you run real evaluations, "quality" for most models is a prior or an assumption. The router is only as honest as the data behind it.

---

## 4. Multi-tenancy: app-level checks + PostgreSQL row-level security
**Problem.** One missing `WHERE organization_id = ...` leaks another customer's data.

**What it does.** Every tenant table carries `organization_id`; API handlers filter by the caller's org. As defence in depth, migration `0002` enables **RLS** with a policy that compares `organization_id` to `current_setting('app.current_org')`. The app sets that with `set_config(..., true)` (**transaction-local**, so it cannot leak across pooled connections) in an `after_begin` hook (`database.py`). No tenant set -> **zero rows (fail closed)**. Workers that must see all tenants set an explicit `app.bypass_rls` flag.

**Trade-off / gotcha you should volunteer.** PostgreSQL **superusers and table owners bypass RLS**. The API must connect as a plain role, otherwise RLS does nothing. `tests/integration/test_postgres_rls.py` proves the behaviour with a non-owner role *and* asserts that the owner sees everything.

**Tested.** Real PostgreSQL 16: isolation, fail-closed, cross-tenant insert/update rejected, no leak across transactions, bypass flag.
**Limit.** RLS is opt-in (`ENABLE_RLS=true`); the default dev setup relies on the application-level checks.

---

## 5. Quality gates that block promotion, and honest evaluation
**Problem.** Teams promote a new prompt/agent version because "it looked fine".

**What it does.** A version can only be promoted to canary/production if the relevant `QualityGate` passes against *recorded evaluation runs* on a versioned dataset (min overall score, max regression versus the current production version, minimum case count). With a gate defined and no evidence, promotion is **blocked** - I found and fixed a bug where it was not. Human review scores are stored separately from automatic scores and never overwrite them.

**Evaluation honesty.** The built-in metrics (faithfulness, groundedness, relevancy...) are **lexical-overlap proxies**, not ground truth. A metric that cannot be computed returns `None` and is excluded rather than counted as perfect. When a workflow was supposed to retrieve evidence and retrieved none, faithfulness and groundedness are **0**, not skipped. (An earlier version graded answers against the agents' own output, which inflated scores; that was circular and has been removed.) An LLM-as-judge and a RAGAS adapter exist but need a live provider.

**Limit.** Proxy metrics are useful for regression *trends*, weak for absolute quality. Quote benchmark numbers only from `scripts/live_benchmark.py` runs on a real model.

---

## Questions to expect, with the short answer
- *Why Postgres and not just SQLite?* Row-level security, real concurrency (row locks, deadlock handling in `db_retry.py`), JSON, and backup/restore - all verified in `tests/integration/`.
- *What happens if two workers pick up the same execution?* Heartbeat plus status transitions guard it, but this is the least-tested path; I would add an explicit lease/`SELECT ... FOR UPDATE SKIP LOCKED` claim before running many workers.
- *What would you do next?* Run the benchmark on a real model, add per-tenant load tests, replace proxy metrics with a calibrated judge, add a worker lease.