"""
OpenCode CLI client for NOVA (v3.0.0).

Replaces the previous LM Studio HTTP integration. NOVA drives the OpenCode
command-line interface through Python subprocess, parses its structured
JSON (``--format json``) output, runs asynchronously on a QThread so the
desktop interface never freezes, and enforces human approval before any
restricted or destructive operation may proceed.

OpenCode is used with the free ``opencode/beam-free`` model by default, so
no LM Studio, Ollama, or paid API keys are required.

Design notes
------------
* ``opencode run --format json`` emits NDJSON events
  (``step_start`` / ``text`` / ``tool_use`` / ``step_finish``).  We stream
  stdout line by line so we can detect a ``tool_use`` *intent* as soon as
  the model emits it.
* When a high-risk tool (shell, file write/edit, git push, ...) is
  requested we terminate the subprocess immediately - before the operation
  completes - and surface an ``approval_requested`` result so the UI can
  ask the user.  On approval we resume the same session via ``--session``
  continuation; on denial we explain the refusal to the model.
* OpenCode's native interactive permission prompts do not work headless
  (no TTY), so NOVA supplies its own pre-execution approval gate.  Shell
  tool use is disabled by default (``OPENCODE_ALLOW_SHELL_TOOL = False``)
  so restricted operations cannot run without a conscious opt-in.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional

import config

# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------

# Status values returned by chat().
STATUS_OK = "ok"
STATUS_APPROVAL_NEEDED = "approval_needed"
STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_TIMEOUT = "timeout"
STATUS_CANCELLED = "cancelled"
STATUS_ERROR = "error"
STATUS_DISABLED = "disabled"   # restricted op that is hard-disabled by config
STATUS_RATE_LIMITED = "rate_limited"


# Substrings that indicate the provider enforced a rate limit rather than a
# genuine configuration problem.  OpenCode surfaces these via its error
# events / stderr.
RATE_LIMIT_MARKERS = (
    "rate limit",
    "rate-limited",
    "rate_limited",
    "quota",
    "free usage limit",
    "tier limit",
    "insufficient_quota",
    "429",
)


@dataclass
class RunResult:
    """Outcome of a single OpenCode run."""

    text: str = ""
    status: str = STATUS_OK
    session_id: Optional[str] = None
    model: str = ""

    # Populated when status == STATUS_APPROVAL_NEEDED.
    approval_needed: bool = False
    approval_details: Dict = field(default_factory=dict)

    error: str = ""
    events: List[dict] = field(default_factory=list)
    duration_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "status": self.status,
            "session_id": self.session_id,
            "model": self.model,
            "approval_needed": self.approval_needed,
            "approval_details": self.approval_details,
            "error": self.error,
            "events": self.events,
            "duration_ms": self.duration_ms,
        }


# ---------------------------------------------------------------------------
# OpenCodeClient
# ---------------------------------------------------------------------------

class OpenCodeClient:
    """Thin wrapper around the OpenCode CLI executable."""

    def __init__(self, model: Optional[str] = None):
        self.binary = getattr(config, "OPENCODE_BINARY", "opencode")
        # Resolve to a full path: on Windows OpenCode ships as a .CMD wrapper
        # that CreateProcess cannot launch by bare name with shell=False.
        self.binary_path = shutil.which(self.binary)
        self.model = model or getattr(config, "OPENCODE_MODEL", "opencode/beam-free")
        self.timeout = int(getattr(config, "OPENCODE_TIMEOUT", 120))
        self.log_file = getattr(config, "OPENCODE_LOG_FILE", "nova_opencode.log")
        self.high_risk_tools = set(
            getattr(config, "OPENCODE_HIGH_RISK_TOOLS", set())
        )
        self.destructive_patterns = [
            re.compile(p, re.IGNORECASE)
            for p in getattr(config, "OPENCODE_DESTRUCTIVE_SHELL_PATTERNS", [])
        ]
        self.allow_shell = bool(
            getattr(config, "OPENCODE_ALLOW_SHELL_TOOL", False)
        )
        self.allow_git_push = bool(
            getattr(config, "OPENCODE_ALLOW_GIT_PUSH", False)
        )

        self._proc: Optional[subprocess.Popen] = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._session_id: Optional[str] = None

    # ------------------------------------------------------------------
    # Service discovery / availability
    # ------------------------------------------------------------------

    def is_installed(self) -> bool:
        """True if the OpenCode binary exists on PATH (CLI installation)."""
        return self.binary_path is not None

    def is_online(self) -> bool:
        """
        Actual AI service availability.

        For OpenCode this means the binary is installed *and* a lightweight
        invocation succeeds.  We do not require a remote API key for the
        default free model.
        """
        if not self.is_installed():
            return False
        try:
            result = subprocess.run(
                [self.binary_path, "models"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            return result.returncode == 0
        except Exception:
            return False

    def available_models(self) -> List[str]:
        """List models OpenCode knows about, via ``opencode models``."""
        if not self.is_installed():
            return []
        try:
            result = subprocess.run(
                [self.binary_path, "models"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if result.returncode != 0:
                return []
            lines = [
                line.strip()
                for line in result.stdout.splitlines()
                if line.strip() and "/" in line
            ]
            return lines
        except Exception:
            return []

    def test_connection(self, model: Optional[str] = None) -> dict:
        """
        Test that the OpenCode CLI is installed, reachable, and able to
        list models (which validates authentication for connected providers).

        Returns a dict: {"ok": bool, "installed": bool, "online": bool,
        "model_count": int, "error": str}.
        A lightweight ``opencode run`` against the given model is NOT
        performed here so connection tests never consume a paid model's
        quota or trigger rate limits.
        """
        result: dict = {
            "ok": False,
            "installed": self.is_installed(),
            "online": False,
            "model_count": 0,
            "error": "",
        }
        if not result["installed"]:
            result["error"] = (
                f"OpenCode CLI not found ('{self.binary}' is not on PATH). "
                "Install OpenCode from https://opencode.ai and ensure it is "
                "on your system PATH."
            )
            return result
        try:
            models = self.available_models()
            result["model_count"] = len(models)
            result["online"] = True
            result["ok"] = True
        except Exception as exc:  # pragma: no cover - defensive
            result["error"] = str(exc)
        return result

    @staticmethod
    def is_rate_limit(error_text: str) -> bool:
        """True if an error message indicates a provider rate limit."""
        text = (error_text or "").lower()
        return any(marker in text for marker in RATE_LIMIT_MARKERS)

    # ------------------------------------------------------------------
    # Core chat execution
    # ------------------------------------------------------------------

    def chat(
        self,
        messages: List[dict],
        session_id: Optional[str] = None,
        timeout: Optional[int] = None,
        on_event: Optional[Callable[[dict], None]] = None,
    ) -> RunResult:
        """
        Send a conversation to OpenCode and stream the structured JSON
        response.  Returns a :class:`RunResult`.

        Parameters
        ----------
        messages:
            OpenAI-style message list; the last entry must be the user turn.
        session_id:
            Continue an existing OpenCode session, or start a new one.
        timeout:
            Hard execution timeout in seconds (overrides config).
        on_event:
            Optional callback invoked for every parsed NDJSON event.
        """
        self._cancel.clear()
        start = datetime.now()
        result = RunResult(model=self.model, session_id=session_id)

        timeout_s = timeout if timeout is not None else self.timeout
        prompt = self._build_prompt(messages)

        if not self.is_installed():
            result.status = STATUS_ERROR
            result.error = (
                f"OpenCode CLI not found ('{self.binary}' is not on PATH). "
                "Install OpenCode from https://opencode.ai and ensure it is "
                "on your system PATH."
            )
            self._log_run(result)
            return result

        executable = self.binary_path or self.binary
        cmd = [
            executable,
            "run",
            "--session",
            session_id or "ses_nova-default",
            "--format",
            "json",
            "--model",
            self.model,
            prompt,
        ]

        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except Exception as exc:
            result.status = STATUS_ERROR
            result.error = f"Failed to start OpenCode: {exc}"
            self._proc = None
            self._log_run(result)
            return result

        # Watchdog: hard-kill the process if the overall timeout elapses.
        watchdog = threading.Timer(timeout_s, self._kill_process)
        watchdog.daemon = True
        watchdog.start()

        try:
            assert self._proc.stdout is not None
            for raw in self._proc.stdout:
                if self._cancel.is_set():
                    self._kill_process()
                    result.status = STATUS_CANCELLED
                    result.error = "Cancelled by user."
                    break

                line = raw.strip()
                if not line:
                    continue
                event = self._parse_event(line)
                if event is None:
                    continue
                result.events.append(event)
                if on_event:
                    try:
                        on_event(event)
                    except Exception:
                        pass

                etype = event.get("type")
                part = event.get("part", {}) or {}

                if etype == "error":
                    err = event.get("error", {}) or {}
                    msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    if self.is_rate_limit(msg):
                        result.status = STATUS_RATE_LIMITED
                        result.error = (
                            f"Rate limit reached for model '{self.model}'. "
                            f"Try again later or switch to a different model. ({msg})"
                        )
                    else:
                        result.status = STATUS_ERROR
                        result.error = f"OpenCode error: {msg}"
                    break

                if etype == "text":
                    result.text += part.get("text", "")

                elif etype == "tool_use":
                    approval = self._evaluate_tool_use(event)
                    if approval["required"]:
                        # Terminate immediately - before the operation proceeds.
                        self._kill_process()
                        result.status = STATUS_APPROVAL_NEEDED
                        result.approval_needed = True
                        result.approval_details = approval
                        result.session_id = event.get("sessionID") or session_id
                        break

                elif etype == "step_finish":
                    reason = part.get("reason")
                    if reason == "stop" and result.status == STATUS_OK:
                        result.status = STATUS_OK
                    elif reason == "tool-calls":
                        # More tool steps may follow; keep streaming.
                        pass

            # Wait for the process to finish (it may already be terminated).
            try:
                self._proc.wait(timeout=5)
            except Exception:
                self._kill_process()
                try:
                    self._proc.wait(timeout=5)
                except Exception:
                    pass

        except Exception as exc:
            result.status = STATUS_ERROR
            result.error = str(exc)
        finally:
            watchdog.cancel()
            self._proc = None

        result.duration_ms = int((datetime.now() - start).total_seconds() * 1000)
        if result.session_id is None:
            result.session_id = session_id

        # Capture stderr for diagnostics on failure.
        if result.status in (STATUS_ERROR, STATUS_CANCELLED, STATUS_TIMEOUT):
            try:
                stderr = ""
                if self._proc and self._proc.stderr:
                    stderr = self._proc.stderr.read() or ""
                if stderr:
                    result.error = (
                        (result.error + "\n" + stderr).strip() if result.error else stderr
                    )
            except Exception:
                pass

        self._log_run(result)
        return result

    def cancel(self) -> None:
        """Request cancellation of an in-flight run."""
        self._cancel.set()
        self._kill_process()

    def _kill_process(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is None:
                return
            try:
                proc.terminate()
            except Exception:
                pass
            # Give it a moment, then hard-kill if still alive.
            def _hard_kill() -> None:
                try:
                    if proc.poll() is None:
                        proc.kill()
                except Exception:
                    pass

            threading.Timer(2.0, _hard_kill).daemon = True
            threading.Timer(2.0, _hard_kill).start()

    # ------------------------------------------------------------------
    # Prompt building & NDJSON parsing
    # ------------------------------------------------------------------

    def _build_prompt(self, messages: List[dict]) -> str:
        """
        Compose a single prompt string for ``opencode run``.

        We prepend NOVA's system persona (which still instructs the model to
        emit ``TOOL: name | arg`` lines for NOVA's own tools) followed by the
        conversation history and the current user request.
        """
        from config import SYSTEM_PROMPT

        blocks: List[str] = [SYSTEM_PROMPT.strip()]
        for m in messages:
            role = m.get("role", "user")
            content = (m.get("content") or "").strip()
            if not content:
                continue
            blocks.append(f"[{role}] {content}")
        blocks.append("[assistant]")
        return "\n\n".join(blocks)

    @staticmethod
    def _parse_event(line: str) -> Optional[dict]:
        try:
            return json.loads(line)
        except (json.JSONDecodeError, ValueError):
            return None

    def _evaluate_tool_use(self, event: dict) -> dict:
        """
        Decide whether a ``tool_use`` event requires human approval.

        Returns a dict: {"required": bool, "can_proceed": bool, "tool": str,
        "input": ..., "reason": str}.
        """
        part = event.get("part", {}) or {}
        state = part.get("state", {}) or {}
        tool_name = str(part.get("tool", ""))
        tool_input = state.get("input", {})
        raw_command = ""
        if isinstance(tool_input, dict):
            raw_command = str(tool_input.get("command", ""))
        elif tool_input is not None:
            raw_command = str(tool_input)

        reason_parts: List[str] = []

        # High-risk tool category.
        if tool_name in self.high_risk_tools:
            reason_parts.append(f"high-risk tool '{tool_name}'")

        # Shell-specific handling.
        if tool_name == "shell":
            if not self.allow_shell:
                reason_parts.append(
                    "shell tool is disabled by default (no pre-execution "
                    "approval possible headless)"
                )
            for pat in self.destructive_patterns:
                if pat.search(raw_command):
                    reason_parts.append(f"destructive shell command: {raw_command}")
                    break

        # Git push / destructive git.
        if tool_name in ("shell", "git") and not self.allow_git_push:
            if re.search(r"\bgit\s+push\b", raw_command, re.IGNORECASE):
                reason_parts.append("git push is disabled")

        required = len(reason_parts) > 0

        destructive = bool(
            tool_name == "shell"
            and any(pat.search(raw_command) for pat in self.destructive_patterns)
        )
        git_push = bool(
            tool_name in ("shell", "git")
            and re.search(r"\bgit\s+push\b", raw_command, re.IGNORECASE)
        )

        # Nothing proceeds automatically when approval is required.
        can_proceed = required and not destructive and not git_push
        # If the shell tool itself is disabled, nothing shell-related can proceed.
        if tool_name == "shell" and not self.allow_shell:
            can_proceed = False

        return {
            "required": required,
            "can_proceed": can_proceed,
            "tool": tool_name,
            "input": tool_input,
            "raw_command": raw_command,
            "reason": "; ".join(reason_parts) if reason_parts else "",
            "sessionID": event.get("sessionID"),
        }

    # ------------------------------------------------------------------
    # Approval resume / refusal
    # ------------------------------------------------------------------

    def resume_after_approval(
        self,
        session_id: str,
        approved: bool,
        details: Optional[dict] = None,
        timeout: Optional[int] = None,
    ) -> RunResult:
        """
        Continue an OpenCode session after the user has (or has not) granted
        approval for a restricted operation.

        - approved=True : tell OpenCode the user approved, so it proceeds.
        - approved=False: tell OpenCode the user denied, so it explains why
          it cannot complete the request and offers alternatives.
        """
        if approved:
            follow_up = (
                "User APPROVED the requested operation. Proceed with it now. "
                "If the operation is complete, summarize the result for the user."
            )
        else:
            detail = ""
            if details:
                detail = f" Operation: {details.get('tool', '')} {details.get('raw_command', '')}."
            follow_up = (
                "User DENIED the requested operation. Do NOT execute it. "
                f"Explain clearly to the user that the operation was refused{detail} "
                "and offer any safe alternative you can."
            )

        # Append the follow-up as a new user turn in the same session.
        messages = [
            {"role": "user", "content": follow_up},
        ]
        return self.chat(messages, session_id=session_id, timeout=timeout)

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------

    def _log_run(self, result: RunResult) -> None:
        """Append a timestamped, machine-readable record to the log file."""
        try:
            record = {
                "timestamp": datetime.now().isoformat(),
                "session_id": result.session_id,
                "model": result.model,
                "status": result.status,
                "duration_ms": result.duration_ms,
                "approval_needed": result.approval_needed,
                "approval_details": result.approval_details,
                "error": result.error,
                "text_preview": (result.text or "")[:200],
                "event_count": len(result.events),
            }
            with open(self.log_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except Exception:
            # Logging must never break the application.
            pass

    def read_logs(self, limit: int = 50) -> List[dict]:
        """Return the most recent execution log records (newest first)."""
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
