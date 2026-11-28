"""Transient database failures must surface as 503 + Retry-After, never as an opaque 500."""
import pytest
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout


@pytest.fixture(scope="module")
def failing_client():
    def pool():
        raise PoolTimeout("QueuePool limit of size 5 overflow 10 reached")

    def conn_lost():
        raise OperationalError("SELECT 1", {}, Exception("server closed the connection unexpectedly"))

    def boom():
        raise RuntimeError("secret internal detail")
    app.add_api_route("/_t/pool", pool)
    app.add_api_route("/_t/conn", conn_lost)
    app.add_api_route("/_t/boom", boom)
    app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", "").startswith("/_t/")] + [r for r in app.router.routes if not getattr(r, "path", "").startswith("/_t/")]  # ahead of the SPA catch-all
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def test_pool_exhaustion_returns_503_with_retry_after(failing_client):
    r = failing_client.get("/_t/pool")
    assert r.status_code == 503 and r.headers["retry-after"] == "2" and "pool exhausted" in r.json()["detail"]


def test_connection_loss_returns_503_and_hides_driver_message(failing_client):
    r = failing_client.get("/_t/conn")
    assert r.status_code == 503 and "closed the connection" not in r.text


def test_other_errors_stay_500_and_do_not_leak_details(failing_client):
    r = failing_client.get("/_t/boom")
    assert r.status_code == 500 and "secret" not in r.text