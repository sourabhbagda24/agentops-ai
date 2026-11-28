# syntax=docker/dockerfile:1
FROM node:22-alpine AS frontend-build
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci || npm install
COPY frontend ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=3000 PYTHONPATH=/app/backend
WORKDIR /app
RUN useradd --create-home --uid 10001 agentops
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY migrations ./migrations
COPY alembic.ini ./
COPY --from=frontend-build /web/dist ./frontend/dist
COPY docker-entrypoint.sh ./
RUN chmod +x docker-entrypoint.sh && chown -R agentops:agentops /app
USER agentops
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=3s --retries=5 CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:%s/healthz'%os.environ.get('PORT','3000'))"
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["api"]
