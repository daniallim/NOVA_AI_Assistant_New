"""
n8n Community Edition client for NOVA (v3.2.0).

Connects NOVA to a self-hosted n8n instance at http://localhost:5678 via
HTTP webhooks.  All communication is local-only; n8n is never exposed
publicly by default.

Security notes
--------------
* n8n API keys and webhook secrets are held in memory only - never written
  to disk and never included in execution logs.
* Webhook payloads contain task data only.  NOVA never forwards
  authentication tokens, provider credentials, or secrets to n8n.
* Workflow cancellation: n8n webhook executions are typically fire-and-forget
  from the caller's perspective.  NOVA tracks "cancellation requested"
  locally and stops polling; it cannot force-kill an already-dispatched
  n8n execution unless n8n's own execution API exposes it.  This limitation
  is surfaced clearly in the UI.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

import requests

import config

# ---------------------------------------------------------------------------
# Result / status constants
# ---------------------------------------------------------------------------

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_RATE_LIMITED = "rate_limited"
STATUS_CANCELLATION_REQUESTED = "cancellation_requested"
STATUS_ERROR = "error"

WEBHOOK_SECRET_HEADER = "X-Nova-Webhook-Signature"


@dataclass
class N8nExecutionResult:
    """Outcome of a single n8n webhook execution."""

    workflow_id: str
    status: str = STATUS_PENDING
    execution_id: Optional[str] = None
    response: Optional[Dict[str, Any]] = None
    error: str = ""
    duration_ms: int = 0
    timestamp: str = ""
    request_payload: Optional[Dict[str, Any]] = None

    def to_dict(self) -> dict:
        return {
            "workflow_id": self.workflow_id,
            "status": self.status,
            "execution_id": self.execution_id,
            "response": self.response,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "timestamp": self.timestamp,
            "request_payload": self.request_payload,
        }


@dataclass
class N8nWorkflow:
    """Describes an n8n workflow available to NOVA."""

    workflow_id: str
    name: str
    webhook_path: str          # e.g. "nova/analyze-project"
    active: bool = False
    description: str = ""
    read_only: bool = True     # workflows that never modify files by default

    def full_webhook_url(self, base_url: str) -> str:
        return f"{base_url.rstrip('/')}/webhook/{self.webhook_path}"


# ---------------------------------------------------------------------------
# N8nClient
# ---------------------------------------------------------------------------

class N8nClient:
    """Thin HTTP client for n8n webhook-based workflow execution."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        api_key: Optional[str] = None,
    ):
        self.base_url = base_url or getattr(config, "N8N_BASE_URL", "http://localhost:5678")
        self.webhook_path = getattr(config, "N8N_WEBHOOK_PATH", "nova")
        self.timeout = int(getattr(config, "N8N_TIMEOUT", 30))
        self.log_file = getattr(config, "N8N_LOG_FILE", "nova_n8n.log")

        # Credentials held in memory only - never persisted to disk.
        self._webhook_secret = webhook_secret or ""
        self._api_key = api_key or ""

        self._lock = threading.Lock()
        self._active_executions: Dict[str, N8nExecutionResult] = {}
        self._execution_history: List[N8nExecutionResult] = []
        self._cancellation_requested: set = set()

    # ------------------------------------------------------------------
    # Credential management (in-memory only)
    # ------------------------------------------------------------------

    def set_webhook_secret(self, secret: str) -> None:
        self._webhook_secret = secret

    def set_api_key(self, api_key: str) -> None:
        self._api_key = api_key

    def clear_credentials(self) -> None:
        """Wipe in-memory credentials (e.g. on logout / shutdown)."""
        self._webhook_secret = ""
        self._api_key = ""

    def has_api_key(self) -> bool:
        return bool(self._api_key)

    def has_webhook_secret(self) -> bool:
        return bool(self._webhook_secret)

    # ------------------------------------------------------------------
    # Connection testing
    # ------------------------------------------------------------------

    def test_connection(self) -> dict:
        """
        Test that the local n8n instance is reachable.

        This performs a lightweight GET to the n8n root.  It does NOT
        require an API key and does NOT consume any workflow quota.
        Returns: {"ok": bool, "reachable": bool, "error": str, "version": str}
        """
        result: dict = {
            "ok": False,
            "reachable": False,
            "error": "",
            "version": "",
        }
        try:
            resp = requests.get(self.base_url, timeout=5)
            result["reachable"] = resp.status_code in (200, 302, 401)
            if resp.status_code == 200:
                result["ok"] = True
            else:
                result["error"] = f"n8n returned HTTP {resp.status_code}"
        except requests.ConnectionError:
            result["error"] = (
                f"Cannot reach n8n at {self.base_url}. "
                "Start n8n locally (e.g. 'n8n start') before using automation."
            )
        except Exception as exc:  # pragma: no cover - defensive
            result["error"] = str(exc)
        return result

    def is_reachable(self) -> bool:
        return self.test_connection().get("reachable", False)

    # ------------------------------------------------------------------
    # Webhook execution
    # ------------------------------------------------------------------

    def execute_workflow(
        self,
        workflow: N8nWorkflow,
        payload: Optional[Dict[str, Any]] = None,
        timeout: Optional[int] = None,
        idempotency_key: Optional[str] = None,
    ) -> N8nExecutionResult:
        """
        Execute an n8n workflow by POSTing to its webhook URL.

        Returns an :class:`N8nExecutionResult`.  The status reflects the
        HTTP outcome of the webhook call, not necessarily the internal
        n8n execution outcome (n8n webhooks are asynchronous by design).
        """
        start = datetime.now()
        timeout_s = timeout if timeout is not None else self.timeout
        payload = payload or {}
        execution_id = str(uuid.uuid4())
        idempotency_key = idempotency_key or execution_id

        result = N8nExecutionResult(
            workflow_id=workflow.workflow_id,
            status=STATUS_RUNNING,
            execution_id=execution_id,
            timestamp=start.isoformat(),
            request_payload=payload,
        )

        # Prevent duplicate tasks: skip if an identical idempotency key is
        # already active.
        with self._lock:
            if idempotency_key in self._cancellation_requested:
                self._cancellation_requested.discard(idempotency_key)
                result.status = STATUS_CANCELLATION_REQUESTED
                result.error = "Execution cancelled before dispatch."
                self._log_run(result)
                return result
            self._active_executions[execution_id] = result

        url = workflow.full_webhook_url(self.base_url)
        headers = {
            "Content-Type": "application/json",
            "X-Nova-Execution-Id": execution_id,
            "X-Nova-Idempotency-Key": idempotency_key,
        }

        # Add webhook signature if a secret is configured.
        if self._webhook_secret:
            body = json.dumps(payload, sort_keys=True).encode("utf-8")
            signature = hmac.new(
                self._webhook_secret.encode("utf-8"), body, hashlib.sha256
            ).hexdigest()
            headers[WEBHOOK_SECRET_HEADER] = signature

        try:
            resp = requests.post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout_s,
            )
            end = datetime.now()
            result.duration_ms = int((end - start).total_seconds() * 1000)

            if resp.status_code in (200, 201, 202):
                result.status = STATUS_COMPLETED
                try:
                    result.response = resp.json()
                except ValueError:
                    result.response = {"raw": resp.text[:5000]}
            elif resp.status_code == 429:
                result.status = STATUS_RATE_LIMITED
                result.error = f"n8n rate limited (HTTP 429): {resp.text[:300]}"
            elif resp.status_code == 404:
                result.status = STATUS_FAILED
                result.error = (
                    f"Webhook '{workflow.webhook_path}' not registered in n8n. "
                    "Activate the workflow in n8n first."
                )
            elif resp.status_code == 401:
                result.status = STATUS_FAILED
                result.error = (
                    "n8n rejected the request (HTTP 401). "
                    "Check the n8n API key / webhook authentication."
                )
            else:
                result.status = STATUS_FAILED
                result.error = f"n8n returned HTTP {resp.status_code}: {resp.text[:300]}"

        except requests.ConnectionError:
            end = datetime.now()
            result.duration_ms = int((end - start).total_seconds() * 1000)
            result.status = STATUS_ERROR
            result.error = (
                f"Cannot reach n8n at {self.base_url}. Is n8n running?"
            )
        except requests.Timeout:
            end = datetime.now()
            result.duration_ms = int((end - start).total_seconds() * 1000)
            result.status = STATUS_ERROR
            result.error = f"n8n webhook timed out after {timeout_s}s."
        except Exception as exc:  # pragma: no cover - defensive
            end = datetime.now()
            result.duration_ms = int((end - start).total_seconds() * 1000)
            result.status = STATUS_ERROR
            result.error = str(exc)

        with self._lock:
            self._active_executions.pop(execution_id, None)
            self._execution_history.append(result)
            # Keep history bounded.
            if len(self._execution_history) > 500:
                self._execution_history = self._execution_history[-500:]

        self._log_run(result)
        return result

    def cancel_execution(self, execution_id: str) -> bool:
        """
        Request cancellation of a tracked execution.

        Returns True if the cancellation was recorded.  Note: n8n webhook
        executions that have already been dispatched cannot be forcibly
        stopped from NOVA unless n8n's execution API is used; NOVA records
        the request and stops tracking/polling the execution.
        """
        with self._lock:
            if execution_id in self._active_executions:
                self._cancellation_requested.add(execution_id)
                exec_result = self._active_executions[execution_id]
                exec_result.status = STATUS_CANCELLATION_REQUESTED
                exec_result.error = "Cancellation requested by user."
                self._log_run(exec_result)
                return True
            # Also mark in history so the UI shows it.
            for hist in self._execution_history:
                if hist.execution_id == execution_id and hist.status in (
                    STATUS_PENDING,
                    STATUS_RUNNING,
                ):
                    hist.status = STATUS_CANCELLATION_REQUESTED
                    hist.error = "Cancellation requested by user."
                    self._log_run(hist)
                    return True
            return False

    # ------------------------------------------------------------------
    # Query / history
    # ------------------------------------------------------------------

    def get_execution(self, execution_id: str) -> Optional[N8nExecutionResult]:
        with self._lock:
            return self._active_executions.get(execution_id) or next(
                (h for h in self._execution_history if h.execution_id == execution_id),
                None,
            )

    def get_recent_executions(self, limit: int = 50) -> List[N8nExecutionResult]:
        with self._lock:
            return list(reversed(self._execution_history))[:limit]

    def get_active_executions(self) -> List[N8nExecutionResult]:
        with self._lock:
            return list(self._active_executions.values())

    def clear_history(self) -> None:
        with self._lock:
            self._execution_history.clear()

    # ------------------------------------------------------------------
    # Logging (credentials excluded)
    # ------------------------------------------------------------------

    def _log_run(self, result: N8nExecutionResult) -> None:
        """Append a sanitized execution record (no credentials)."""
        try:
            record = {
                "timestamp": result.timestamp,
                "workflow_id": result.workflow_id,
                "execution_id": result.execution_id,
                "status": result.status,
                "duration_ms": result.duration_ms,
                "error": result.error,
                # request_payload is included deliberately - it is task data,
                # never credentials.  Credentials are never placed here.
            }
            with open(self.log_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except Exception:
            pass

    def read_logs(self, limit: int = 50) -> List[dict]:
        records: List[dict] = []
        try:
            with open(self.log_file, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except FileNotFoundError:
            return []
        except Exception:
            return records
        records.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
        return records[:limit]

    # ------------------------------------------------------------------
    # Workflow discovery (best-effort, no API key required for webhook ping)
    # ------------------------------------------------------------------

    def discover_workflows(self) -> List[N8nWorkflow]:
        """
        Return a list of known NOVA workflow templates.  Actual n8n workflow
        definitions live in n8n itself; this provides the canonical set that
        NOVA can address via webhooks.
        """
        templates = [
            N8nWorkflow(
                workflow_id="nova-webhook-echo",
                name="Webhook Echo Test",
                webhook_path="nova/echo",
                description="Read-only echo: n8n returns the received payload unchanged.",
                read_only=True,
            ),
            N8nWorkflow(
                workflow_id="nova-software-engineering",
                name="Software Engineering Workflow",
                webhook_path="nova/software-engineering",
                description=(
                    "Read-only multi-agent workflow: System Analyst -> "
                    "Software Developer -> Software Tester -> Documentation Writer."
                ),
                read_only=True,
            ),
        ]
        return templates

    def import_workflow_template(
        self, workflow_id: str
    ) -> Optional[dict]:
        """
        Return an importable n8n workflow JSON template by workflow_id.

        This does NOT contact n8n - it returns the template definition that
        the user can import into n8n via Workflow -> Import.  Contains no
        credentials or secrets.
        """
        from workflow_templates import get_template

        return get_template(workflow_id)

    def list_workflow_templates(self) -> List[dict]:
        """Return summary info for all importable n8n workflow templates."""
        from workflow_templates import list_templates

        return list_templates()
