import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="agentops-test-")
os.environ.update({
    "APP_ENV": "test", "SECRET_KEY": "test-secret-key-that-is-long-enough-0123456789", "DATABASE_URL": os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_TMP}/test.db",
    "RATE_LIMIT_PER_MINUTE": "1000000", "AUTH_RATE_LIMIT_PER_MINUTE": "100000", "EXECUTION_MODE": "inline", "ALLOW_CHAOS": "true",
    "LOG_LEVEL": "WARNING", "REDIS_URL": "", "WEB_ALLOWED_DOMAINS": "example.com",
    # tests must not depend on (or use) whatever is in your real .env: real keys, e-mail sending and opt-in features are forced off
    "EMBEDDING_BACKEND": "local", "GROQ_API_KEY": "", "GEMINI_API_KEY": "", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "",
    "SMTP_HOST": "", "SMTP_FROM": "", "SMTP_USER": "", "SMTP_PASSWORD": "", "EMAIL_API_PROVIDER": "", "EMAIL_API_KEY": "", "ALERT_EMAIL_ENABLED": "false", "ALERT_EMAIL_TO": "",
    "JUDGE_ON_RUNS": "false", "STREAM_TOKENS": "false", "QUERY_REWRITE": "false", "RERANKER": "none",
})
os.environ.pop("REDIS_URL")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import itertools  # noqa: E402

import pytest  # noqa: E402
from app.main import app  # noqa: E402
from app.providers import registry  # noqa: E402
from app.reliability.circuit_breaker import breaker  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

_counter = itertools.count(1)


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_state():
    breaker.reset()
    registry.clear_overrides()
    yield
    breaker.reset()
    registry.clear_overrides()


class Org:
    """A registered organisation with helpers."""

    def __init__(self, client: TestClient, email: str, token: str, refresh: str) -> None:
        self.client, self.email, self.token, self.refresh = client, email, token, refresh

    @property
    def h(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, url, **kw):
        return self.client.get(url, headers=self.h, **kw)

    def post(self, url, json=None, **kw):
        return self.client.post(url, headers=self.h, json=json, **kw)

    def patch(self, url, json=None, **kw):
        return self.client.patch(url, headers=self.h, json=json, **kw)

    def put(self, url, json=None, **kw):
        return self.client.put(url, headers=self.h, json=json, **kw)

    def delete(self, url, **kw):
        return self.client.delete(url, headers=self.h, **kw)

    def workflow_id(self, name_contains: str = "deterministic demo") -> str:
        return next(w["id"] for w in self.get("/api/v1/workflows").json() if name_contains in w["name"])

    def run(self, input_text: str = "Compare Northwind Analytics and Contoso Insights pricing plans.", workflow: str | None = None, **kw) -> dict:
        r = self.post(f"/api/v1/workflows/{workflow or self.workflow_id()}/execute", {"input_text": input_text, **kw})
        assert r.status_code in (200, 202), r.text
        return r.json()


@pytest.fixture
def make_org(client):
    def factory(name: str = "Test Org") -> Org:
        n = next(_counter)
        email = f"user{n}@example.com"
        r = client.post("/api/v1/auth/register", json={"email": email, "password": "operator123", "organization_name": f"{name} {n}"})
        assert r.status_code == 201, r.text
        return Org(client, email, r.json()["access_token"], r.json()["refresh_token"])
    return factory


@pytest.fixture
def org(make_org):
    return make_org()