#!/bin/sh
set -e
case "$1" in
  api)
    [ "${RUN_MIGRATIONS:-true}" = "true" ] && alembic upgrade head
    exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-3000}" --proxy-headers
    ;;
  worker) exec celery -A app.worker.celery_app worker -l info -Q celery,agentops,default -c "${WORKER_CONCURRENCY:-4}" ;;
  beat)   exec celery -A app.worker.celery_app beat -l info ;;
  *)      exec "$@" ;;
esac
