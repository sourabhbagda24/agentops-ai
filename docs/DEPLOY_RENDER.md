# Deploying on Render (with Groq)

Status: **written but not run.** I had no Render account or Docker in the build environment, so treat the first deploy as a test and read the logs. Plan limits and free-tier behaviour change; check render.com before you rely on them.

## What gets deployed
One Docker web service (API + built dashboard, same origin → no CORS setup) and one managed PostgreSQL. Executions run in background threads (`EXECUTION_MODE=thread`), so **no Redis and no Celery worker** are needed.

## Steps
1. Push the project to a GitHub repo (do not commit `.env`; `.gitignore` already excludes it).
2. Render dashboard → **New → Blueprint** → select the repo. Render reads `render.yaml` and creates the web service + `agentops-db`.
3. When asked for `GROQ_API_KEY`, paste your key (it is marked `sync: false`, so it lives only in Render).
4. Wait for the build. The container entrypoint runs `alembic upgrade head`, then starts uvicorn on Render's `$PORT`.
5. Open `https://<your-service>.onrender.com/healthz` → `{"status":"ok"}`; `/readyz` should report the database as ok.
6. Open the site root → register an organisation → **Settings → Providers** (or rely on the env key) → **Models**: add a Groq model (provider `groq`, the exact model name from Groq's model list, tier `large`, price per 1M tokens from Groq's pricing page) and **disable the mock models**.
7. Overview → **Run demo**.

## Things that will bite you
- **Keep `SECRET_KEY` stable.** It signs JWTs *and* derives the key that encrypts stored provider keys. Changing it logs everyone out and makes saved provider credentials undecryptable (re-enter them).
- **Free instances can sleep / restart.** A restart kills in-flight threads. The app now runs a recovery loop (every `RECOVERY_INTERVAL_SECONDS`, default 60) that resumes executions whose heartbeat is older than `STALE_EXECUTION_SECONDS` (default 300), skipping ones still running in the same process. So an interrupted run resumes after ~5 minutes instead of staying "running" forever. Lower `STALE_EXECUTION_SECONDS` if you want faster recovery, but not below your longest single LLM step.
- **Cold start**: the first request after a sleep is slow.
- **One instance only.** There is no cross-instance lease yet (see `docs/BASELINE_REPORT.md`); do not scale the web service beyond 1 instance.
- **Rate limits are in-memory** without Redis, so they are per instance. Fine for one instance.
- **Groq free-tier limits** apply: if a run fails with 429s, the retry/fallback/circuit-breaker behaviour will show up in Observability → LLM calls. Lower request volume or add a second provider as fallback.
- The managed free Postgres has its own limits/expiry on Render's side; check them and keep a backup (`pg_dump`) of anything you care about.
- Never paste API keys into the chat, the repo, or `render.yaml`.

## Environment variables the app reads in production
`APP_ENV=production` (set), `SECRET_KEY` (≥ 32 chars, generated), `DATABASE_URL` (from the database; `postgres://` is accepted and converted), `EXECUTION_MODE=thread`, `AUTO_CREATE_TABLES=false`, `GROQ_API_KEY`. Production start-up refuses a default secret, SQLite, or wildcard CORS, so a misconfiguration fails loudly instead of running unsafe.