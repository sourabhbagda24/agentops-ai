from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SECRET = "change-me-in-production"


class Settings(BaseSettings):
    app_name: str = "AgentOps AI"
    app_env: str = "development"  # development | test | staging | production
    secret_key: str = DEFAULT_SECRET
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 14
    database_url: str = "sqlite:///./agentops.db"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    auto_create_tables: bool = True  # dev/test convenience; production uses Alembic
    enable_rls: bool = False  # PostgreSQL row level security (needs migration 0002 + non-superuser role)

    # Redis / execution
    redis_url: str | None = None
    execution_mode: str = "inline"  # inline | thread | celery
    thread_pool_size: int = 4
    celery_task_time_limit: int = 900
    max_workflow_steps: int = 20
    retry_base_delay: float = 0.5
    max_retry_cap: int = 5  # hard upper bound for any retry policy
    max_revisions_cap: int = 3
    stale_execution_seconds: int = 300
    lease_seconds: int = 60  # a worker owns an execution for this long and renews it from a background thread; a dead worker's lease simply expires
    recovery_interval_seconds: int = 60  # thread mode: how often this process looks for interrupted executions (celery mode uses beat)

    # Security
    rate_limit_per_minute: int = 240
    auth_rate_limit_per_minute: int = 20
    max_failed_logins: int = 8
    lockout_minutes: int = 15
    metrics_token: str | None = None
    allow_chaos: bool = False  # chaos endpoints are refused in production regardless

    # Provider credentials (env only; never logged)
    openai_api_key: str | None = None
    groq_api_key: str | None = None
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    anthropic_base_url: str = "https://api.anthropic.com"
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    provider_timeout_seconds: float = 60.0

    # Billing (optional). Without STRIPE_SECRET_KEY plans are managed manually and gate usage limits only.
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_price_team: str | None = None
    stripe_price_enterprise: str | None = None
    stripe_api_base: str = "https://api.stripe.com"
    app_base_url: str = "http://localhost:3000"

    # E-mail notifications (optional). Leave SMTP_HOST empty to disable. Gmail: smtp.gmail.com / 587 / app password.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_starttls: bool = True
    smtp_ssl: bool = False  # implicit TLS (port 465); overrides starttls
    smtp_timeout_seconds: float = 10.0
    # E-mail over HTTPS instead of SMTP (works where SMTP ports are blocked, e.g. some networks and Render). 'resend' or 'brevo'; needs EMAIL_API_KEY and SMTP_FROM.
    email_api_provider: str = ""
    email_api_key: str | None = None
    alert_email_min_severity: str = "medium"  # low|medium|high|critical: alerts at or above this are e-mailed (needs SMTP_HOST + SMTP_FROM)
    alert_email_to: str = ""  # extra comma-separated recipients; the organisation's active owners and admins always get it
    alert_email_enabled: bool = False

    # Embeddings: 'local' = deterministic hashed n-gram vectors (no network, lexical-semantic only); 'openai' = /embeddings on the OpenAI-compatible endpoint
    retrieval_top_k: int = 8  # chunks the engine auto-retrieves per question (document_search default for agents)
    embedding_backend: str = "local"
    embedding_model: str = "text-embedding-3-small"
    embedding_min_similarity: float = 0.15
    reranker: str = "none"  # 'none' | 'heuristic' | 'llm': re-order the retrieved chunks (off by default: measure it on your documents first)
    llm_rerank_candidates: int = 12  # chunks sent to the model when RERANKER=llm
    query_rewrite: bool = False  # one extra LLM call per search: rewrites the question before searching
    rag_llm_model: str = ""  # '' = the router picks an enabled model; or 'groq/<model-name>' to force Groq for rewrite + rerank
    rerank_candidates: int = 30  # how many chunks the reranker looks at before cutting back to top_k

    # Token streaming to the UI (SSE)
    stream_tokens: bool = False
    stream_buffer_events: int = 2000  # per-execution replay buffer so a late subscriber still sees the tokens

    # LLM judge on live runs (opt-in: it costs one extra model call per judged run)
    judge_on_runs: bool = False
    judge_sample_rate: float = 1.0  # share of live runs that get judged (stable per execution id)
    judge_model: str = ""  # '' = let the router pick; or 'provider/model'

    # Observability
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "agentops-api"
    log_level: str = "INFO"
    log_json: bool = True

    # Tools
    web_allowed_domains: str = ""  # comma separated allowlist for the web_fetch tool
    sandbox_timeout_seconds: int = 5
    sandbox_memory_mb: int = 256
    enable_vision: bool = False  # expensive multimodal processing is opt-in
    enable_ocr: bool = False

    # Optional integrations
    neo4j_uri: str | None = None
    neo4j_user: str | None = None
    neo4j_password: str | None = None

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def web_domain_list(self) -> list[str]:
        return [d.strip().lower() for d in self.web_allowed_domains.split(",") if d.strip()]

    @property
    def sqlalchemy_database_url(self) -> str:
        if self.database_url.startswith("postgres://"):
            return "postgresql+psycopg://" + self.database_url[len("postgres://"):]
        if self.database_url.startswith("postgresql://"):
            return "postgresql+psycopg://" + self.database_url[len("postgresql://"):]
        return self.database_url

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    def validate_for_runtime(self) -> None:
        """Fail fast on unsafe production configuration."""
        if self.is_production:
            if self.secret_key == DEFAULT_SECRET or len(self.secret_key) < 32:
                raise RuntimeError("SECRET_KEY must be set to a random value of at least 32 characters in production")
            if self.sqlalchemy_database_url.startswith("sqlite"):
                raise RuntimeError("SQLite is not supported in production; set DATABASE_URL to PostgreSQL")
            if "*" in self.cors_origin_list:
                raise RuntimeError("Wildcard CORS origins are not allowed in production")
        if self.execution_mode not in {"inline", "thread", "celery"}:
            raise RuntimeError("EXECUTION_MODE must be inline, thread or celery")
        if self.execution_mode == "celery" and not self.redis_url:
            raise RuntimeError("EXECUTION_MODE=celery requires REDIS_URL")


@lru_cache
def get_settings() -> Settings:
    return Settings()