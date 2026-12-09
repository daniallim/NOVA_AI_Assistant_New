import os

import pytest
import requests

from n8n_client import STATUS_COMPLETED, STATUS_FAILED, N8nClient, N8nWorkflow

N8N_BASE_URL = os.getenv("NOVA_N8N_BASE_URL", "http://localhost:5678")


def _n8n_reachable(base_url: str) -> bool:
    try:
        resp = requests.get(base_url, timeout=3)
        return resp.status_code in (200, 302, 401)
    except Exception:
        return False


@pytest.fixture
def n8n_client():
    return N8nClient(base_url=N8N_BASE_URL)


@pytest.mark.skipif(
    not _n8n_reachable(N8N_BASE_URL),
    reason=f"n8n not reachable at {N8N_BASE_URL} (start n8n or set NOVA_N8N_BASE_URL)",
)
def test_webhook_communication_read_only(n8n_client):
    """Read-only webhook communication: NOVA -> n8n -> response back to NOVA.

    Verifies the webhook channel is functional.  n8n may return 404 if no
    workflow is registered at that path - that still proves communication
    works.  No files are modified.
    """
    wf = N8nWorkflow(
        workflow_id="nova-webhook-echo",
        name="Echo Test",
        webhook_path="nova/echo",
        read_only=True,
    )
    payload = {
        "test": "echo",
        "message": "NOVA read-only integration test",
        "project_directory": "",
    }
    result = n8n_client.execute_workflow(wf, payload=payload, timeout=15)

    # Communication works if we get any structured HTTP response from n8n.
    # 200/202 = a workflow is registered; 404 = no workflow registered yet.
    assert result.status in (STATUS_COMPLETED, STATUS_FAILED), result.error
    assert result.execution_id is not None
    assert result.duration_ms >= 0


@pytest.mark.skipif(
    not _n8n_reachable(N8N_BASE_URL),
    reason=f"n8n not reachable at {N8N_BASE_URL}",
)
def test_nonexistent_webhook_reports_failure(n8n_client):
    """A workflow whose webhook isn't registered in n8n fails gracefully."""
    wf = N8nWorkflow(
        workflow_id="nova-nonexistent",
        name="Nonexistent",
        webhook_path="nova/this-does-not-exist",
        read_only=True,
    )
    result = n8n_client.execute_workflow(wf, payload={"x": 1}, timeout=10)
    assert result.status == STATUS_FAILED
    assert result.error
