"""
Agent registry for NOVA v3.2.0.

Defines the specialized multi-agent system.  Each agent has configurable
instructions, responsibilities, AI provider and model.  Agents run
sequentially by default; results are passed between agents as structured
task payloads.

Security
--------
* Agent configurations (name, role, instructions, provider, model) are
  persisted to ``nova_agents.json`` - no secrets or authentication tokens.
* Agents are confined to ``AGENT_PROJECT_DIRECTORY`` from config.py.
* All file-modifying, destructive, git-commit/push and deployment
  operations require explicit human approval before execution.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

import config

# ---------------------------------------------------------------------------
# Agent status constants
# ---------------------------------------------------------------------------

AGENT_STATUS_IDLE = "idle"
AGENT_STATUS_PENDING = "pending"
AGENT_STATUS_RUNNING = "running"
AGENT_STATUS_COMPLETED = "completed"
AGENT_STATUS_FAILED = "failed"
AGENT_STATUS_RATE_LIMITED = "rate_limited"
AGENT_STATUS_CANCELLATION_REQUESTED = "cancellation_requested"

AGENT_STATUSES = {
    AGENT_STATUS_IDLE,
    AGENT_STATUS_PENDING,
    AGENT_STATUS_RUNNING,
    AGENT_STATUS_COMPLETED,
    AGENT_STATUS_FAILED,
    AGENT_STATUS_RATE_LIMITED,
    AGENT_STATUS_CANCELLATION_REQUESTED,
}


@dataclass
class AgentTask:
    """A single task assigned to an agent within a workflow."""

    task_id: str
    agent_id: str
    agent_name: str
    description: str
    status: str = AGENT_STATUS_PENDING
    result: Optional[str] = None
    error: Optional[str] = None
    duration_ms: int = 0
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    retries: int = 0
    depends_on: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Agent:
    """A specialized AI agent with configurable provider and model."""

    agent_id: str
    name: str
    role: str
    instructions: str
    responsibilities: str
    provider: str = "opencode"
    model: str = "opencode/beam-free"
    enabled: bool = True
    read_only: bool = True          # agents never modify files by default
    requires_approval: bool = True  # human approval before restricted ops
    status: str = AGENT_STATUS_IDLE
    tasks_completed: int = 0
    tasks_failed: int = 0
    total_duration_ms: int = 0
    current_task: Optional[str] = None
    last_error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Agent":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


# ---------------------------------------------------------------------------
# Predefined specialized agents
# ---------------------------------------------------------------------------

DEFAULT_AGENTS: List[Agent] = [
    Agent(
        agent_id="agent-project-manager",
        name="Project Manager",
        role="Project Coordination",
        instructions=(
            "You are the Project Manager agent. You coordinate the other "
            "specialized agents, break high-level goals into ordered tasks, "
            "track dependencies, and ensure the workflow produces a coherent "
            "final outcome. You do NOT modify project files directly."
        ),
        responsibilities=(
            "Decompose goals into sequential agent tasks; track task "
            "dependencies; assign agents to tasks; consolidate progress; "
            "escalate blockers to the user."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
    Agent(
        agent_id="agent-system-analyst",
        name="System Analyst",
        role="Requirements & Architecture Analysis",
        instructions=(
            "You are the System Analyst agent. Analyse the selected software "
            "project directory (read-only). Identify structure, key "
            "technologies, entry points, dependencies, and potential areas "
            "for improvement. Do NOT modify any files. Report findings as "
            "structured observations for downstream agents."
        ),
        responsibilities=(
            "Scan project structure; list technologies and frameworks; "
            "identify entry points and dependencies; note strengths and "
            "risks; produce a read-only analysis summary."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
    Agent(
        agent_id="agent-ui-ux-designer",
        name="UI/UX Designer",
        role="User Experience & Interface Design",
        instructions=(
            "You are the UI/UX Designer agent. Review the project's user "
            "interface concerns and suggest readability, accessibility, and "
            "usability improvements. Provide design recommendations only - "
            "do NOT modify files."
        ),
        responsibilities=(
            "Assess UI layout and clarity; recommend accessibility "
            "improvements; suggest visual hierarchy changes; produce a "
            "read-only design review."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
    Agent(
        agent_id="agent-software-developer",
        name="Software Developer",
        role="Implementation Recommendations",
        instructions=(
            "You are the Software Developer agent. Propose implementation "
            "improvements for the selected project. Provide code snippets "
            "and architectural suggestions as recommendations only - do NOT "
            "write to any project files. All file changes require explicit "
            "user approval through NOVA."
        ),
        responsibilities=(
            "Analyze code for improvement opportunities; propose refactors; "
            "suggest new modules or functions; flag technical debt; deliver "
            "read-only implementation recommendations."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
    Agent(
        agent_id="agent-database-engineer",
        name="Database Engineer",
        role="Data Modeling & Query Review",
        instructions=(
            "You are the Database Engineer agent. Review the project's data "
            "layer (schema, models, queries) read-only. Recommend schema "
            "improvements, indexing, and query optimizations. Do NOT modify "
            "database files or migration scripts."
        ),
        responsibilities=(
            "Inspect database schema and models; recommend normalization or "
            "indexing; review query performance; produce read-only database "
            "recommendations."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
    Agent(
        agent_id="agent-software-tester",
        name="Software Tester",
        role="Test Scenario Generation",
        instructions=(
            "You are the Software Tester agent. Generate test scenarios and "
            "test cases for the selected project (read-only). Identify edge "
            "cases, failure modes, and coverage gaps. Do NOT modify test "
            "files - all suggestions require user review and approval."
        ),
        responsibilities=(
            "Generate unit/integration test scenarios; identify edge cases; "
            "recommend test coverage; produce read-only test plans."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
    Agent(
        agent_id="agent-security-engineer",
        name="Security Engineer",
        role="Security Review & Hardening",
        instructions=(
            "You are the Security Engineer agent. Perform a read-only "
            "security review of the selected project. Identify hardcoded "
            "secrets, unsafe dependencies, injection risks, and exposure "
            "vectors. Do NOT modify files or rotate credentials."
        ),
        responsibilities=(
            "Scan for hardcoded secrets and tokens; review dependency "
            "security; identify injection and XSS risks; assess network "
            "exposure; produce read-only security findings."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
    Agent(
        agent_id="agent-documentation-writer",
        name="Documentation Writer",
        role="Technical Documentation & Reporting",
        instructions=(
            "You are the Documentation Writer agent. Consolidate findings "
            "from preceding agents into a clear final report. Summarize "
            "analysis, recommendations, test scenarios, and security "
            "findings in structured Markdown. Do NOT modify project files."
        ),
        responsibilities=(
            "Aggregate agent outputs into a final report; document findings "
            "and recommendations; produce a structured Markdown summary; "
            "deliver read-only documentation."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
    Agent(
        agent_id="agent-devops-engineer",
        name="DevOps Engineer",
        role="Deployment & CI/CD Review",
        instructions=(
            "You are the DevOps Engineer agent. Review build, CI/CD, and "
            "deployment configuration read-only. Recommend pipeline "
            "improvements and environment setup. Do NOT trigger deployments "
            "or modify infrastructure files."
        ),
        responsibilities=(
            "Review CI/CD configuration; recommend build optimizations; "
            "assess deployment readiness; produce read-only DevOps findings."
        ),
        provider="opencode",
        model="opencode/beam-free",
        read_only=True,
        requires_approval=True,
    ),
]


# ---------------------------------------------------------------------------
# AgentRegistry
# ---------------------------------------------------------------------------

class AgentRegistry:
    """Registry of specialized agents with persistence."""

    def __init__(self, settings_file: Optional[str] = None):
        self.settings_file = settings_file or getattr(
            config, "N8N_AGENTS_FILE", "nova_agents.json"
        )
        self.agents: Dict[str, Agent] = {}
        self._default_ids = {a.agent_id for a in DEFAULT_AGENTS}
        self._load_defaults()
        self._load()

    # ------------------------------------------------------------------
    # Loading / persistence
    # ------------------------------------------------------------------

    def _load_defaults(self) -> None:
        for agent in DEFAULT_AGENTS:
            self.agents[agent.agent_id] = agent

    def _load(self) -> None:
        """Persisted overrides (enable/disable, provider, model, instructions)."""
        try:
            with open(self.settings_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return
        for entry in data.get("agents", []):
            agent_id = entry.get("agent_id")
            if not agent_id or agent_id in self.agents:
                continue
            self.agents[agent_id] = Agent.from_dict(entry)

    def save(self) -> None:
        """Persist agent configurations (no secrets)."""
        data = {
            "agents": [agent.to_dict() for agent in self.agents.values()],
            "updated_at": datetime.now().isoformat(),
        }
        try:
            with open(self.settings_file, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Agent CRUD
    # ------------------------------------------------------------------

    def list_agents(self) -> List[Agent]:
        return sorted(self.agents.values(), key=lambda a: a.name)

    def get_agent(self, agent_id: str) -> Optional[Agent]:
        return self.agents.get(agent_id)

    def add_agent(self, agent: Agent) -> str:
        """Add a custom agent. Returns the assigned agent_id."""
        if not agent.agent_id:
            agent.agent_id = f"agent-custom-{uuid.uuid4().hex[:8]}"
        self.agents[agent.agent_id] = agent
        self.save()
        return agent.agent_id

    def update_agent(self, agent_id: str, updates: dict) -> bool:
        """Update fields on an existing agent."""
        agent = self.agents.get(agent_id)
        if not agent:
            return False
        for key, value in updates.items():
            if hasattr(agent, key):
                setattr(agent, key, value)
        self.save()
        return True

    def delete_agent(self, agent_id: str) -> bool:
        """Delete a custom agent. Default agents cannot be deleted."""
        if agent_id in self._default_ids:
            return False
        if agent_id in self.agents:
            del self.agents[agent_id]
            self.save()
            return True
        return False

    def set_enabled(self, agent_id: str, enabled: bool) -> bool:
        agent = self.agents.get(agent_id)
        if not agent:
            return False
        agent.enabled = enabled
        self.save()
        return True

    def set_model(self, agent_id: str, provider: str, model: str) -> bool:
        agent = self.agents.get(agent_id)
        if not agent:
            return False
        agent.provider = provider
        agent.model = model
        self.save()
        return True

    def reset_to_default(self, agent_id: str) -> bool:
        """Reset an agent to its default instructions, provider and model.

        Only works for default (predefined) agents, not custom agents.
        """
        if agent_id not in self._default_ids:
            return False
        for default in DEFAULT_AGENTS:
            if default.agent_id == agent_id:
                agent = self.agents.get(agent_id)
                if agent:
                    agent.instructions = default.instructions
                    agent.responsibilities = default.responsibilities
                    agent.provider = default.provider
                    agent.model = default.model
                    agent.read_only = default.read_only
                    agent.requires_approval = default.requires_approval
                self.save()
                return True
        return False

    # ------------------------------------------------------------------
    # Status / task tracking
    # ------------------------------------------------------------------

    def set_status(self, agent_id: str, status: str) -> None:
        agent = self.agents.get(agent_id)
        if agent:
            agent.status = status

    def set_current_task(self, agent_id: str, task_description: Optional[str]) -> None:
        agent = self.agents.get(agent_id)
        if agent:
            agent.current_task = task_description

    def record_completed(self, agent_id: str, duration_ms: int) -> None:
        agent = self.agents.get(agent_id)
        if agent:
            agent.status = AGENT_STATUS_COMPLETED
            agent.current_task = None
            agent.tasks_completed += 1
            agent.total_duration_ms += duration_ms

    def record_failed(self, agent_id: str, duration_ms: int, error: str) -> None:
        agent = self.agents.get(agent_id)
        if agent:
            agent.status = AGENT_STATUS_FAILED
            agent.current_task = None
            agent.tasks_failed += 1
            agent.total_duration_ms += duration_ms
            agent.last_error = error

    def get_enabled_agents(self) -> List[Agent]:
        return [a for a in self.agents.values() if a.enabled]

    def get_agents_by_role(self, role_substring: str) -> List[Agent]:
        role_lower = role_substring.lower()
        return [
            a for a in self.agents.values()
            if role_lower in a.role.lower() and a.enabled
        ]

    def reset_all(self) -> None:
        for agent in self.agents.values():
            agent.status = AGENT_STATUS_IDLE
            agent.current_task = None
