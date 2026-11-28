"""Completion e-mail: recipient stored on the workflow, sent once per run, never breaks the run."""
import pytest
from app import notifications
from app.config import get_settings

STEPS = [{"key": "writer", "agent_role": "writer", "instructions": "Write a short answer."}]


@pytest.fixture
def smtp_on(monkeypatch):
    s = get_settings()
    for k, v in {"smtp_host": "smtp.test", "smtp_from": "agentops@test.local"}.items():
        monkeypatch.setattr(s, k, v)
    sent = []
    monkeypatch.setattr(notifications, "_send", lambda msg: sent.append(msg))
    return sent


_n = iter(range(1, 1000))


def make(org, **kw):
    r = org.post("/api/v1/workflows", {"name": f"Notify wf {next(_n)}", "steps": STEPS, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_notify_email_is_saved_and_returned(org):
    wf = make(org, notify_email="boss@example.com")
    assert wf["notify_email"] == "boss@example.com"
    assert org.get(f"/api/v1/workflows/{wf['id']}").json()["notify_email"] == "boss@example.com"
    steps = [{"key": "writer", "agent_role": "writer", "instructions": "Write a short answer."}]
    cleared = org.put(f"/api/v1/workflows/{wf['id']}", {"name": wf["name"], "steps": steps}).json()
    assert cleared["notify_email"] is None


def test_invalid_email_rejected(org):
    assert org.post("/api/v1/workflows", {"name": "x1", "steps": STEPS, "notify_email": "not-an-email"}).status_code == 422


def test_mail_sent_once_with_result_and_link(org, smtp_on):
    wf = make(org, notify_email="boss@example.com")
    ex = org.run("Explain what an agent platform does.", workflow=wf["id"])
    assert ex["status"] == "succeeded"
    assert len(smtp_on) == 1
    msg = smtp_on[0]
    assert msg["To"] == "boss@example.com" and "Done" in msg["Subject"]
    assert f"#/executions/{ex['id']}" in msg.get_content()


def test_no_mail_without_recipient_or_without_smtp(org, smtp_on, monkeypatch):
    wf = make(org)
    org.run("Explain what an agent platform does.", workflow=wf["id"])
    assert smtp_on == []
    wf2 = make(org, notify_email="boss@example.com")
    monkeypatch.setattr(get_settings(), "smtp_host", None)
    org.run("Explain what an agent platform does.", workflow=wf2["id"])
    assert smtp_on == []


def test_smtp_failure_does_not_break_the_run(org, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "smtp_host", "smtp.test")
    monkeypatch.setattr(s, "smtp_from", "agentops@test.local")

    def boom(msg):
        raise OSError("connection refused")

    monkeypatch.setattr(notifications, "_send", boom)
    wf = make(org, notify_email="boss@example.com")
    assert org.run("Explain what an agent platform does.", workflow=wf["id"])["status"] == "succeeded"


def test_header_injection_is_not_possible():
    class E:
        status, total_tokens, actual_cost, output_text, failure_class, error_message, id = "succeeded", 1, 0.0, "ok", None, None, "x"

    with pytest.raises(ValueError):
        notifications.build_message(to="a@b.com\nBcc: evil@x.com", workflow_name="w", execution=E(), link="http://x")