"""
Async n8n worker for NOVA v3.2.0.

Runs n8n workflow executions on a QThread so the desktop interface never
freezes.  Emits signals for completion, errors, progress, and cancellation.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import QObject, Signal

from n8n_client import N8nClient, N8nWorkflow


class N8nWorker(QObject):
    """Runs an n8n workflow execution on a QThread.

    Emits:
      finished(result)        - execution completed
      error(message)          - execution failed
      cancelled(execution_id) - cancellation was requested
      log(message)            - execution-log lines
    """

    finished = Signal(object)
    error = Signal(str)
    cancelled = Signal(str)
    log = Signal(str)

    def __init__(self, client: N8nClient, workflow: N8nWorkflow,
                 payload: Optional[Dict[str, Any]] = None,
                 timeout: Optional[int] = None,
                 idempotency_key: Optional[str] = None):
        super().__init__()
        self.client = client
        self.workflow = workflow
        self.payload = payload or {}
        self.timeout = timeout
        self.idempotency_key = idempotency_key

    def run(self) -> None:
        try:
            result = self.client.execute_workflow(
                self.workflow,
                payload=self.payload,
                timeout=self.timeout,
                idempotency_key=self.idempotency_key,
            )
            if result.status == "cancellation_requested":
                self.cancelled.emit(result.execution_id or "")
            elif result.status in ("failed", "error"):
                self.error.emit(result.error or f"n8n execution failed ({result.status}).")
            else:
                self.finished.emit(result)
        except Exception as exc:
            self.error.emit(str(exc))


class SequentialAgentRunner(QObject):
    """Executes agents sequentially on a QThread.

    Each agent's structured result is passed to the next agent as task
    input.  Stops on the first failure unless the workflow is configured
    to continue.
    """

    finished = Signal(list)   # list of AgentTask results
    error = Signal(str)
    progress = Signal(str, str)  # agent_id, status
    log = Signal(str)

    def __init__(self, agents, run_agent_fn, max_steps=20):
        super().__init__()
        self.agents = agents
        self.run_agent_fn = run_agent_fn
        self.max_steps = max_steps
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        results: list = []
        context: Dict[str, Any] = {}  # structured results passed between agents
        steps = 0

        try:
            for agent in self.agents:
                if self._cancel:
                    self.log.emit("Workflow cancelled by user.")
                    break
                if steps >= self.max_steps:
                    self.log.emit(f"Maximum step limit ({self.max_steps}) reached.")
                    break
                steps += 1

                agent_id = agent.agent_id
                self.progress.emit(agent_id, "running")
                self.log.emit(f"Agent running: {agent.name} ({agent.role})")

                try:
                    result = self.run_agent_fn(agent, context)
                except Exception as exc:
                    self.progress.emit(agent_id, "failed")
                    self.error.emit(f"Agent {agent.name} failed: {exc}")
                    return

                task_result = {
                    "agent_id": agent_id,
                    "agent_name": agent.name,
                    "role": agent.role,
                    "status": result.get("status", "completed"),
                    "result": result.get("result", ""),
                    "error": result.get("error"),
                    "duration_ms": result.get("duration_ms", 0),
                }
                results.append(task_result)

                if result.get("status") == "completed":
                    self.progress.emit(agent_id, "completed")
                    context[agent_id] = result.get("result", "")
                    self.log.emit(f"Agent completed: {agent.name}")
                else:
                    self.progress.emit(agent_id, "failed")
                    self.error.emit(f"Agent {agent.name}: {result.get('error', 'unknown error')}")
                    return

            self.finished.emit(results)
        except Exception as exc:
            self.error.emit(str(exc))


class AgentRunnerWorker(QObject):
    """QThread wrapper for SequentialAgentRunner."""

    finished = Signal(list)
    error = Signal(str)
    progress = Signal(str, str)
    log = Signal(str)

    def __init__(self, runner: SequentialAgentRunner):
        super().__init__()
        self.runner = runner

    def run(self) -> None:
        self.runner.run()
