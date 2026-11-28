# Load test (Locust)

What was measured, how to repeat it, and what it does and does not show. Numbers are from ONE small machine; read the limits section before quoting them.

## How to run it yourself
```bash
# 1. run the backend (PostgreSQL recommended; thread mode; only mock models = no LLM cost)
EXECUTION_MODE=thread uvicorn app.main:app --port 8000      # from backend/
# 2. create the load-test organisation, a document and 30 API keys (writes loadtest/keys.json, git-ignored)
python loadtest/seed.py --email load@example.com --password '...' --keys 30
# 3a. web UI at http://localhost:8089
locust -f loadtest/locustfile.py --host http://localhost:8000
# 3b. or headless, with CSV output
locust -f loadtest/locustfile.py --host http://localhost:8000 --headless -u 50 -r 10 -t 90s --csv loadtest/out/run
```
Traffic mix per virtual user (each uses its own API key, so each has its own rate-limit bucket): dashboard `/metrics/overview` + `/alerts` (weight 6),
executions list (4), document search (4), trace ingest of 5 spans (3), workflows list (2), traces list (2), and a real workflow run that is polled
until it finishes (1). "workflow end-to-end" is a synthetic row: POST execute until the run reaches a final status.

## Setup used
2 vCPU, 8 GB RAM, Linux; backend (single uvicorn process, thread mode), PostgreSQL 16 and Locust **all on the same machine**, so they compete for the 2 cores.
Python 3.13. Only the built-in mock models (no real LLM). One organisation, 30 keys, ramp 10 users/s, 90 s per stage. Each stage started with the data
left by the previous one (a few hundred runs, a few thousand trace spans).

## Result 1: a real bug found and fixed
The first run showed everything slowing down at 50 users, led by `GET /metrics/overview`. Cause: that endpoint loaded **every execution** as an
object and ran one extra query per execution (232 SQL statements for 225 runs, growing with history), and it also returned **empty**
`quality_trend`, `model_usage`, `agent_performance` and `recent_incidents`, so those Overview cards were blank. Now 14 grouped SQL statements
regardless of history (125 ms -> 24 ms with the same numbers), and the lists are filled. `tests/test_overview.py` fails if the statement count ever grows with
history again.

| Users | Version | Requests | Failures | Req/s | p50 | p95 | p99 |
|---|---|---|---|---|---|---|---|
| 20 | before | 1,797 | 0 | 20.2 | 18 ms | 140 ms | 1,100 ms |
| 20 | after | 1,811 | 0 | 20.3 | 17 ms | 52 ms | 1,000 ms |
| 50 | before | 3,492 | 0 | 39.2 | 150 ms | 1,600 ms | 12,000 ms |
| 50 | after | 4,439 | 0 | 49.8 | 28 ms | 160 ms | 1,100 ms |
| 100 | before | 2,736 | 0 | 30.7 | 1,600 ms | 5,400 ms | 7,300 ms |
| 100 | after | 7,450 | 0 | 83.5 | 130 ms | 450 ms | 11,000 ms |

(The p99 column includes the polled workflow runs, which take seconds by design.)

At 100 users, per endpoint, p50 / p95 after the fix: overview 190 / 510 ms, alerts 94 / 330, document search 100 / 370, executions 120 / 390,
trace ingest 150 / 470, workflow execute (accepting the run) 200 / 590.

## Result 2: workflow runs are the limit, and a bigger thread pool did not help
"Workflow end-to-end" with mock models takes about 1 s at 5, 20 and 50 users (at 50 users it was 12 s before the overview fix, because the slow overview
queries were starving the run threads too), and about 25 s (p50, 38 s p95) at 100 users, where it is the first thing to degrade. Raising
`THREAD_POOL_SIZE` from 4 to 16 did not improve it (29 s p50). So the limit here is not the number of worker threads: runs share one Python process (the GIL)
with all the API traffic. CPU was about 60% of the 2 cores at 100 users, with the load generator and PostgreSQL taking the rest.
What this suggests, **not tested here**: run workflows in separate processes (`EXECUTION_MODE=celery`, or several instances now that leases exist) so they stop
competing with the API for one core.

## What this does NOT show
- **Real LLM latency.** Mock models answer instantly; a real run takes seconds and is mostly waiting, which changes how many runs fit in a worker.
- **Capacity of a real server.** The generator and database shared 2 cores with the app, so absolute numbers are a floor, not a forecast. Re-run on your target hardware.
- **Zero failures is for this mix and this ramp only.** No test beyond 100 users, no soak test (hours), no spike test, no failure injection under load.
- **Several instances / Celery / Redis rate limiting** were not load tested. The in-memory rate limiter is per process.
- **Other heavy endpoints.** `GET /observability/summary` still loads rows for its time window as objects; it was not in the traffic mix and may need the same treatment.
- The data volume was small (hundreds of runs). Latency percentiles in the overview use the newest 5,000 runs by design.