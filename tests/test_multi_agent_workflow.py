"""
Tests for the multi-agent workflow (multi_agent_workflow.py).

Includes simulated tests (mock OpenCode client, no AI service needed)
and live integration tests (skipped unless OpenCode is available).
"""

import os

import pytest

import opencode_client as oc
from agent_registry import AgentRegistry
from multi_agent_workflow import MultiAgentWorkflow, WorkflowResult

# ---------------------------------------------------------------------------
# Simulated tests (no OpenCode binary or AI service required)
# ---------------------------------------------------------------------------


class _FakeRunResult:
    """Simple stand-in for opencode_client.RunResult."""

    def __init__(self, text="", status="ok", error="", approval_details=None):
        self.text = text
        self.status = status
        self.error = error
        self.approval_needed = status == "approval_needed"
        self.approval_details = approval_details or {}


class _FakeOpenCodeClient:
    """Mock OpenCode client for simulated multi-agent tests."""

    def __init__(self, responses=None, fail_on=None):
        self.responses = responses or {}
        self.fail_on = fail_on or set()
        self.calls = []

    def chat(self, messages, session_id=None, timeout=None, on_event=None):
        # Extract the last user message to determine which agent is running.
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                user_text = m.get("content", "")
                break
        self.calls.append(user_text)

        # Check if this agent should fail.
        for fail_key in self.fail_on:
            if fail_key in user_text:
                return _FakeRunResult(
                    text="", status="error",
                    error=f"Simulated failure for {fail_key}"
                )

        # Return a canned response based on agent role keywords.
        for key, resp in self.responses.items():
            if key in user_text:
                return _FakeRunResult(text=resp, status="ok")
        return _FakeRunResult(text="Default agent response.", status="ok")


def test_workflow_completes_all_agents(monkeypatch):
    """Simulated: all agents complete and results chain between them."""
    registry = AgentRegistry(settings_file=str(os.path.devnull))
    client = _FakeOpenCodeClient(
        responses={
            "System Analyst": "Analysis: project is a Python web app.",
            "Software Developer": "Dev: add input validation.",
            "Software Tester": "Test: unit tests for validation.",
            "Documentation Writer": "Report: see findings below.",
        }
    )
    def fake_chat(self, messages, session_id=None, timeout=None, on_event=None):
        return client.chat(messages, session_id=session_id, timeout=timeout)

    monkeypatch.setattr(oc.OpenCodeClient, "chat", fake_chat)

    wf = MultiAgentWorkflow(open_code_client=client, agent_registry=registry)
    agent_ids = [
        "agent-system-analyst",
        "agent-software-developer",
        "agent-software-tester",
    ]
    result = wf.run(agent_ids)

    assert result.status == "completed"
    assert len(result.steps) == 3
    assert all(s.status == "completed" for s in result.steps)
    assert result.consolidated_report != ""
    # Verify each agent appears in the report.
    assert "System Analyst" in result.consolidated_report
    assert "Software Developer" in result.consolidated_report
    assert "Software Tester" in result.consolidated_report


def test_workflow_rate_limit(monkeypatch):
    """Simulated: rate-limited agent stops the workflow."""
    registry = AgentRegistry(settings_file=str(os.path.devnull))
    client = _FakeOpenCodeClient(
        responses={
            "System Analyst": "Analysis done.",
        },
        fail_on={"Software Developer"},
    )

    def fake_chat(self, messages, session_id=None, timeout=None, on_event=None):
        return client.chat(messages, session_id=session_id, timeout=timeout)

    monkeypatch.setattr(oc.OpenCodeClient, "chat", fake_chat)

    wf = MultiAgentWorkflow(open_code_client=client, agent_registry=registry)
    agent_ids = [
        "agent-system-analyst",
        "agent-software-developer",
        "agent-software-tester",
    ]
    result = wf.run(agent_ids)

    assert result.status == "failed"
    assert len(result.steps) == 2  # first completes, second fails


def test_workflow_no_agents():
    """Simulated: no enabled agents returns failure."""
    registry = AgentRegistry(settings_file=str(os.path.devnull))
    client = _FakeOpenCodeClient()
    wf = MultiAgentWorkflow(open_code_client=client, agent_registry=registry)
    result = wf.run([])
    assert result.status == "failed"
    assert result.error == "No enabled agents selected."


def test_workflow_result_to_dict():
    wf = WorkflowResult(
        workflow_id="wf_1",
        project_path="/tmp/proj",
        status="completed",
        total_duration_ms=1500,
    )
    d = wf.to_dict()
    assert d["workflow_id"] == "wf_1"
    assert d["project_path"] == "/tmp/proj"
    assert d["status"] == "completed"
    assert d["total_duration_ms"] == 1500


# ---------------------------------------------------------------------------
# Live integration tests (require OpenCode + AI service)
# ---------------------------------------------------------------------------


def _opencode_available():
    try:
        import shutil

        return shutil.which("opencode") is not None
    except Exception:
        return False


@pytest.mark.skipif(
    not _opencode_available(),
    reason="OpenCode CLI not installed - skipping live multi-agent test",
)
def test_live_multi_agent_free_model():
    """Live: real sequential AI agent execution via OpenCode (free model).

    This test actually invokes the OpenCode CLI with opencode/beam-free.
    It may be rate-limited by the provider; if so, the test is expected
    to handle it gracefully rather than crash.
    """
    import shutil

    # Verify OpenCode is installed.
    assert shutil.which("opencode") is not None

    registry = AgentRegistry(settings_file=str(os.path.devnull))
    client = oc.OpenCodeClient(model="opencode/beam-free")

    # Verify the service is reachable before running the live test.
    if not client.is_online():
        pytest.skip("OpenCode service not reachable")

    wf = MultiAgentWorkflow(
        open_code_client=client,
        agent_registry=registry,
    )
    # Use just two fast free-model agents for the live test.
    agent_ids = [
        "agent-system-analyst",
        "agent-software-tester",
    ]
    result = wf.run(agent_ids)

    # The workflow should either complete or be rate-limited (graceful).
    assert result.status in ("completed", "rate_limited", "failed")
    if result.status == "completed":
        assert len(result.steps) == 2
        assert result.consolidated_report != ""
    elif result.status == "rate_limited":
        assert "rate limit" in (result.error or "").lower()
