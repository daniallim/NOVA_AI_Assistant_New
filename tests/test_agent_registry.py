"""
Tests for the agent registry (agent_registry.py).

Fully unit-tested; no OpenCode binary, n8n instance, or network access required.
"""

from pathlib import Path

from agent_registry import (
    AGENT_STATUS_COMPLETED,
    AGENT_STATUS_FAILED,
    AGENT_STATUS_IDLE,
    DEFAULT_AGENTS,
    Agent,
    AgentRegistry,
)


def _tmp_agents(tmp_path):
    return str(tmp_path / "nova_agents.json")


def test_nine_default_agents():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    agents = registry.list_agents()
    assert len(agents) == 9

    expected_roles = {
        "Project Coordination",
        "Requirements & Architecture Analysis",
        "User Experience & Interface Design",
        "Implementation Recommendations",
        "Data Modeling & Query Review",
        "Test Scenario Generation",
        "Security Review & Hardening",
        "Technical Documentation & Reporting",
        "Deployment & CI/CD Review",
    }
    actual_roles = {a.role for a in agents}
    assert actual_roles == expected_roles


def test_all_default_agents_read_only_and_approval():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    for agent in registry.list_agents():
        assert agent.read_only is True
        assert agent.requires_approval is True
        assert agent.status == AGENT_STATUS_IDLE


def test_add_custom_agent():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    before = len(registry.list_agents())
    agent_id = registry.add_agent(Agent(
        agent_id="",
        name="My Custom Agent",
        role="Custom Role",
        instructions="Do custom things read-only.",
        responsibilities="Custom responsibility.",
        provider="opencode",
        model="opencode/beam-free",
        enabled=True,
    ))
    assert agent_id and agent_id.startswith("agent-custom-")
    assert len(registry.list_agents()) == before + 1
    assert registry.get_agent(agent_id).name == "My Custom Agent"


def test_delete_custom_agent():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    before = len(registry.list_agents())
    agent_id = registry.add_agent(Agent(
        agent_id="",
        name="Temp Agent",
        role="Temp",
        instructions="temp",
        responsibilities="temp",
    ))
    assert registry.delete_agent(agent_id) is True
    assert len(registry.list_agents()) == before


def test_cannot_delete_default_agent():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    default_id = DEFAULT_AGENTS[0].agent_id
    assert registry.delete_agent(default_id) is False


def test_enable_disable_agent():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    agent_id = registry.list_agents()[0].agent_id
    registry.set_enabled(agent_id, False)
    assert registry.get_agent(agent_id).enabled is False
    registry.set_enabled(agent_id, True)
    assert registry.get_agent(agent_id).enabled is True


def test_set_model():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    agent_id = registry.list_agents()[0].agent_id
    registry.set_model(agent_id, "ollama", "ollama/llama3")
    agent = registry.get_agent(agent_id)
    assert agent.provider == "ollama"
    assert agent.model == "ollama/llama3"


def test_status_transitions():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    agent_id = registry.list_agents()[0].agent_id
    registry.set_status(agent_id, "running")
    assert registry.get_agent(agent_id).status == "running"
    registry.record_completed(agent_id, 1500)
    agent = registry.get_agent(agent_id)
    assert agent.status == AGENT_STATUS_COMPLETED
    assert agent.tasks_completed == 1
    assert agent.total_duration_ms == 1500


def test_record_failed():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    agent_id = registry.list_agents()[0].agent_id
    registry.record_failed(agent_id, 500, "rate limited")
    agent = registry.get_agent(agent_id)
    assert agent.status == AGENT_STATUS_FAILED
    assert agent.tasks_failed == 1
    assert agent.last_error == "rate limited"


def test_get_enabled_agents():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    registry.set_enabled(registry.list_agents()[0].agent_id, False)
    enabled = registry.get_enabled_agents()
    assert len(enabled) == 8


def test_persistence(tmp_path):
    settings_file = str(tmp_path / "nova_agents.json")
    registry = AgentRegistry(settings_file=settings_file)
    agent_id = registry.list_agents()[0].agent_id
    registry.set_enabled(agent_id, False)
    registry.set_model(agent_id, "ollama", "ollama/llama3")
    registry.save()

    # Reload from disk.
    registry2 = AgentRegistry(settings_file=settings_file)
    agent = registry2.get_agent(agent_id)
    assert agent.enabled is False
    assert agent.provider == "ollama"
    assert agent.model == "ollama/llama3"

    # Verify no credentials written.
    with open(settings_file, "r", encoding="utf-8") as fh:
        content = fh.read()
    assert "api_key" not in content.lower()
    assert "webhook_secret" not in content.lower()
    assert "sk-" not in content


def test_reset_all():
    registry = AgentRegistry(settings_file=_tmp_agents(Path("/tmp")))
    agent_id = registry.list_agents()[0].agent_id
    registry.record_completed(agent_id, 100)
    registry.reset_all()
    assert registry.get_agent(agent_id).status == AGENT_STATUS_IDLE
    assert registry.get_agent(agent_id).current_task is None
