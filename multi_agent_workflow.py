"""
Real multi-agent workflow orchestration for NOVA v3.2.1.

Executes specialized AI agents sequentially via the OpenCode CLI client.
Each agent receives its instructions plus the structured results of all
preceding agents as context.  Produces a complete consolidated report.

Security
--------
* Agents are confined to the selected project directory.
* File-modifying, destructive, git-commit/push and deployment operations
  require explicit human approval (via the OpenCode safety gate).
* Never automatically switches to paid API models.
* Rate limits, retries, cancellations and unavailable models are handled
  gracefully.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional

import config
from agent_registry import Agent, AgentRegistry
from opencode_client import (
    STATUS_APPROVAL_NEEDED,
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_RATE_LIMITED,
    STATUS_TIMEOUT,
    OpenCodeClient,
    RunResult,
)


@dataclass
class AgentStepResult:
    """Result from a single agent step in a workflow."""

    agent_id: str
    agent_name: str
    role: str
    status: str = "pending"
    result: str = ""
    error: str = ""
    duration_ms: int = 0
    started_at: str = ""
    completed_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class WorkflowResult:
    """Outcome of a complete multi-agent workflow."""

    workflow_id: str
    project_path: Optional[str]
    status: str = "pending"
    steps: List[AgentStepResult] = field(default_factory=list)
    consolidated_report: str = ""
    error: str = ""
    total_duration_ms: int = 0
    started_at: str = ""
    completed_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# MultiAgentWorkflow
# ---------------------------------------------------------------------------


class MultiAgentWorkflow:
    """Orchestrates real sequential AI agent collaboration via OpenCode."""

    def __init__(
        self,
        open_code_client: OpenCodeClient,
        agent_registry: AgentRegistry,
        project_manager=None,
        max_retries: int = None,
        max_steps: int = None,
    ):
        self.client = open_code_client
        self.registry = agent_registry
        self.project_manager = project_manager
        self.max_retries = max_retries or getattr(
            config, "AGENT_MAX_RETRIES", 2
        )
        self.max_steps = max_steps or getattr(
            config, "AGENT_MAX_STEPS_PER_WORKFLOW", 20
        )

    # ------------------------------------------------------------------
    # Project context
    # ------------------------------------------------------------------


    def _project_context(self) -> str:
        """Build a read-only project context string for agent prompts."""
        if self.project_manager is None:
            return "No project selected."
        proj = self.project_manager.selected_project
        if proj is None:
            return "No project selected."
        lines = []
        lines.append(f"Project: {proj.name}")
        lines.append(f"Path: {proj.path}")
        if proj.stack:
            if proj.stack.languages:
                lines.append(f"Languages: {', '.join(proj.stack.languages)}")
            if proj.stack.frameworks:
                lines.append(f"Frameworks: {', '.join(proj.stack.frameworks)}")
            if proj.stack.is_git_repo:
                lines.append("Git repository: yes")
                if proj.stack.git_remote:
                    lines.append(f"Git remote: {proj.stack.git_remote}")
        if proj.description:
            lines.append(f"Description: {proj.description}")
        return "\n".join(lines)


    # ------------------------------------------------------------------
    # Single agent execution via OpenCode (real AI generation)
    # ------------------------------------------------------------------


    def _run_agent(
        self,
        agent: Agent,
        prior_results: Dict[str, str],
        attempt: int = 0,
    ) -> AgentStepResult:
        """Run a single agent through OpenCode with real AI generation.

        The agent receives its own instructions plus the structured results
        of all preceding agents as context.  Returns an AgentStepResult.
        """
        started = datetime.now()
        step = AgentStepResult(
            agent_id=agent.agent_id,
            agent_name=agent.name,
            role=agent.role,
            status="running",
            started_at=started.isoformat(),
        )

        # Build context from previous agent results.
        context_parts: List[str] = []
        if prior_results:
            context_parts.append("Results from previous agents:")
            for aid, text in prior_results.items():
                prev_agent = self.registry.get_agent(aid)
                prev_name = prev_agent.name if prev_agent else aid
                context_parts.append(f"  - {prev_name}: {text[:2000]}")

        project_ctx = self._project_context()

        # Compose the prompt for this agent.
        messages = [
            {
                "role": "system",
                "content": (
                    "You are NOVA.  You are acting as a specialized agent "
                    "in a multi-agent workflow.  Follow your agent "
                    "instructions exactly.  Respond with your findings and "
                    "recommendations only.  Do NOT claim to have executed "
                    "tools you have not executed.  If a file modification "
                    "is needed, describe the change - do not make it."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"{project_ctx}\n\n"
                    f"Agent Role: {agent.role}\n"
                    f"Agent Instructions:\n{agent.instructions}\n"
                    f"Agent Responsibilities:\n{agent.responsibilities}\n"
                )
                + (
                    "\n\n" + "\n".join(context_parts)
                    if context_parts
                    else ""
                )
                + (
                    "\n\nIMPORTANT: You are operating in READ-ONLY mode. "
                    "Do not modify any project files.  Provide findings "
                    "and recommendations as text only."
                ),
            },
        ]

        try:
            result: RunResult = self.client.chat(
                messages,
                timeout=config.OPENCODE_TIMEOUT,
            )
        except Exception as exc:
            step.status = "failed"
            step.error = str(exc)
            step.duration_ms = int(
                (datetime.now() - started).total_seconds() * 1000
            )
            step.completed_at = datetime.now().isoformat()
            return step

        ended = datetime.now()
        step.duration_ms = int((ended - started).total_seconds() * 1000)
        step.completed_at = ended.isoformat()

        if result.status == STATUS_RATE_LIMITED:
            step.status = "rate_limited"
            step.error = result.error or "Rate limit reached."
            return step

        if result.status == STATUS_CANCELLED:
            step.status = "cancelled"
            step.error = "Cancelled by user."
            return step

        if result.status == STATUS_APPROVAL_NEEDED:
            # Restricted operation requested - needs human approval.
            # The agent itself cannot proceed; mark as needing approval.
            step.status = "approval_needed"
            step.error = (
                "Restricted operation requested - human approval required. "
                f"Details: {result.approval_details}"
            )
            return step

        if result.status in (STATUS_ERROR, STATUS_TIMEOUT):
            step.status = "failed"
            step.error = result.error or f"Agent run failed ({result.status})."
            if attempt < self.max_retries:
                # Retry once with a fresh context.
                return self._run_agent(agent, prior_results, attempt + 1)
            return step

        # Success.
        step.status = "completed"
        step.result = result.text or ""
        return step


    # ------------------------------------------------------------------
    # Full workflow execution
    # ------------------------------------------------------------------


    def run(
        self,
        agent_ids: List[str],
        workflow_id: Optional[str] = None,
        on_step: Optional[Callable[[AgentStepResult], None]] = None,
    ) -> WorkflowResult:
        """Run agents sequentially.  Each agent receives prior results.

        Returns a WorkflowResult with a consolidated report.
        """
        started = datetime.now()
        workflow_id = workflow_id or f"wf-{started.strftime('%Y%m%d%H%M%S')}"

        wf_result = WorkflowResult(
            workflow_id=workflow_id,
            project_path=(
                self.project_manager.selected_project.path
                if self.project_manager
                and self.project_manager.selected_project
                else None
            ),
            status="running",
            started_at=started.isoformat(),
        )

        agents: List[Agent] = []
        for aid in agent_ids:
            agent = self.registry.get_agent(aid)
            if agent and agent.enabled:
                agents.append(agent)

        if not agents:
            wf_result.status = "failed"
            wf_result.error = "No enabled agents selected."
            wf_result.completed_at = datetime.now().isoformat()
            return wf_result

        prior_results: Dict[str, str] = {}

        try:
            for idx, agent in enumerate(agents):
                if idx >= self.max_steps:
                    wf_result.status = "failed"
                    wf_result.error = (
                        f"Maximum step limit ({self.max_steps}) reached."
                    )
                    break

                # Update agent status in registry.
                self.registry.set_status(agent.agent_id, "running")
                self.registry.set_current_task(
                    agent.agent_id, f"Workflow step {idx + 1}"
                )

                step = self._run_agent(agent, prior_results)
                wf_result.steps.append(step)

                if on_step:
                    on_step(step)

                if step.status == "completed":
                    self.registry.record_completed(
                        agent.agent_id, step.duration_ms
                    )
                    prior_results[agent.agent_id] = step.result
                    self.registry.set_status(agent.agent_id, "completed")
                    self.registry.set_current_task(agent.agent_id, None)
                elif step.status == "rate_limited":
                    self.registry.set_status(
                        agent.agent_id, "rate_limited"
                    )
                    wf_result.status = "rate_limited"
                    wf_result.error = step.error or "Rate limit reached."
                    break
                elif step.status == "cancelled":
                    self.registry.set_status(
                        agent.agent_id, "cancellation_requested"
                    )
                    wf_result.status = "cancelled"
                    break
                elif step.status == "approval_needed":
                    self.registry.set_status(
                        agent.agent_id, "failed"
                    )
                    wf_result.status = "approval_needed"
                    break
                else:
                    self.registry.record_failed(
                        agent.agent_id, step.duration_ms, step.error or "failed"
                    )
                    wf_result.status = "failed"
                    break

            # Build consolidated report.
            if wf_result.status in ("running", "completed"):
                wf_result.status = "completed"
                wf_result.consolidated_report = self._build_report(
                    wf_result.steps
                )

        except Exception as exc:
            wf_result.status = "failed"
            wf_result.error = str(exc)

        ended = datetime.now()
        wf_result.completed_at = ended.isoformat()
        wf_result.total_duration_ms = int(
            (ended - started).total_seconds() * 1000
        )

        # Record project execution.
        if (
            self.project_manager
            and self.project_manager.selected_project
        ):
            self.project_manager.record_execution(
                self.project_manager.selected_project.project_id
            )

        return wf_result


    # ------------------------------------------------------------------
    # Report building
    # ------------------------------------------------------------------


    def _build_report(self, steps: List[AgentStepResult]) -> str:
        """Build a consolidated Markdown report from agent steps."""
        lines: List[str] = []
        lines.append("# NOVA Multi-Agent Workflow Report")
        lines.append("")
        lines.append(
            f"Workflow ID: {steps[0].agent_id if steps else 'n/a'}"
        )
        lines.append(f"Total steps: {len(steps)}")
        lines.append("")
        lines.append("## Agent Results")
        lines.append("")
        for step in steps:
            lines.append(f"### {step.agent_name} ({step.role})")
            lines.append(f"- Status: {step.status}")
            lines.append(f"- Duration: {step.duration_ms}ms")
            if step.error:
                lines.append(f"- Error: {step.error}")
            if step.result:
                lines.append(f"- Result:\n{step.result[:3000]}")
            lines.append("")
        lines.append("## Summary")
        lines.append("")
        completed = sum(
            1 for s in steps if s.status == "completed"
        )
        failed = sum(
            1 for s in steps if s.status in ("failed", "rate_limited")
        )
        lines.append(f"- Completed: {completed}/{len(steps)}")
        lines.append(f"- Failed: {failed}/{len(steps)}")
        return "\n".join(lines)
