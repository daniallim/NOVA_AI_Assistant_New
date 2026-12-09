"""
Tests for the n8n client (n8n_client.py).

Fully unit-tested; no n8n instance or network access required.
"""


import n8n_client as nc
from n8n_client import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_RATE_LIMITED,
    N8nClient,
    N8nExecutionResult,
    N8nWorkflow,
)


def test_execution_result_to_dict():
    r = N8nExecutionResult(
        workflow_id="wf_1",
        status=STATUS_COMPLETED,
        execution_id="exec_123",
        response={"ok": True},
        duration_ms=150,
    )
    d = r.to_dict()
    assert d["workflow_id"] == "wf_1"
    assert d["status"] == STATUS_COMPLETED
    assert d["execution_id"] == "exec_123"
    assert d["response"] == {"ok": True}
    assert d["duration_ms"] == 150


def test_workflow_full_webhook_url():
    wf = N8nWorkflow(
        workflow_id="wf_echo",
        name="Echo",
        webhook_path="nova/echo",
        read_only=True,
    )
    url = wf.full_webhook_url("http://localhost:5678")
    assert url == "http://localhost:5678/webhook/nova/echo"


def test_test_connection_unreachable(monkeypatch):
    def fake_get(url, timeout=5):
        raise Exception("connection refused")

    monkeypatch.setattr(nc.requests, "get", fake_get)
    client = N8nClient(base_url="http://localhost:9999")
    result = client.test_connection()
    assert result["reachable"] is False
    assert result["ok"] is False
    assert result["error"]


def test_execute_workflow_404(monkeypatch):
    class FakeResp:
        status_code = 404
        text = "not found"

        def json(self):
            raise ValueError("no json")

    monkeypatch.setattr(
        nc.requests, "post", lambda *a, **k: FakeResp()
    )
    client = N8nClient(base_url="http://localhost:5678")
    wf = N8nWorkflow(
        workflow_id="wf_missing",
        name="Missing",
        webhook_path="nova/does-not-exist",
        read_only=True,
    )
    result = client.execute_workflow(wf, payload={"x": 1})
    assert result.status == STATUS_FAILED
    assert "not registered" in result.error.lower()


def test_execute_workflow_429_rate_limit(monkeypatch):
    class FakeResp:
        status_code = 429
        text = "rate limited"

        def json(self):
            raise ValueError("no json")

    monkeypatch.setattr(
        nc.requests, "post", lambda *a, **k: FakeResp()
    )
    client = N8nClient(base_url="http://localhost:5678")
    wf = N8nWorkflow(
        workflow_id="wf_rl",
        name="RateLimited",
        webhook_path="nova/echo",
        read_only=True,
    )
    result = client.execute_workflow(wf, payload={"x": 1})
    assert result.status == STATUS_RATE_LIMITED


def test_execute_workflow_success(monkeypatch):
    class FakeResp:
        status_code = 200
        text = '{"echo": "ok"}'

        def json(self):
            return {"echo": "ok"}

    monkeypatch.setattr(
        nc.requests, "post", lambda *a, **k: FakeResp()
    )
    client = N8nClient(base_url="http://localhost:5678")
    wf = N8nWorkflow(
        workflow_id="wf_ok",
        name="OK",
        webhook_path="nova/echo",
        read_only=True,
    )
    result = client.execute_workflow(wf, payload={"x": 1})
    assert result.status == STATUS_COMPLETED
    assert result.response == {"echo": "ok"}
    assert result.duration_ms >= 0


def test_cancel_execution_not_found():
    client = N8nClient(base_url="http://localhost:5678")
    assert client.cancel_execution("nonexistent-id") is False


def test_discover_workflows_includes_echo():
    client = N8nClient(base_url="http://localhost:5678")
    wfs = client.discover_workflows()
    ids = {w.workflow_id for w in wfs}
    assert "nova-webhook-echo" in ids
    assert "nova-software-engineering" in ids
    echo = next(w for w in wfs if w.workflow_id == "nova-webhook-echo")
    assert echo.read_only is True


def test_credentials_in_memory_only():
    client = N8nClient(
        base_url="http://localhost:5678",
        webhook_secret="super-secret",
        api_key="sk-test-123",
    )
    assert client.has_webhook_secret() is True
    assert client.has_api_key() is True
    client.clear_credentials()
    assert client.has_webhook_secret() is False
    assert client.has_api_key() is False
