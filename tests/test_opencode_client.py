"""
Tests for the OpenCode CLI client (opencode_client.py).

These tests do not require the OpenCode binary to be installed; they exercise
the NDJSON parsing, the pre-execution approval evaluation, and result handling
in isolation.
"""


import json

import opencode_client as oc
from opencode_client import (
    STATUS_OK,
    STATUS_RATE_LIMITED,
    OpenCodeClient,
    RunResult,
)


def test_parse_event_valid():
    line = '{"type":"text","part":{"text":"hello"}}'
    ev = oc.OpenCodeClient._parse_event(line)
    assert ev == {"type": "text", "part": {"text": "hello"}}


def test_parse_event_invalid():
    assert oc.OpenCodeClient._parse_event("not json") is None
    assert oc.OpenCodeClient._parse_event("") is None


def test_evaluate_tool_use_high_risk_shell(monkeypatch):
    # Shell tool disabled by default -> approval required, cannot proceed.
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_SHELL_TOOL", False)
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_GIT_PUSH", False)
    client = OpenCodeClient()
    event = {
        "type": "tool_use",
        "sessionID": "ses_abc",
        "part": {
            "tool": "shell",
            "state": {"input": {"command": "dir"}},
        },
    }
    decision = client._evaluate_tool_use(event)
    assert decision["required"] is True
    assert decision["tool"] == "shell"
    assert decision["can_proceed"] is False


def test_evaluate_tool_use_destructive_rm(monkeypatch):
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_SHELL_TOOL", True)
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_GIT_PUSH", False)
    client = OpenCodeClient()
    event = {
        "type": "tool_use",
        "sessionID": "ses_abc",
        "part": {
            "tool": "shell",
            "state": {"input": {"command": "rm -rf /tmp/foo"}},
        },
    }
    decision = client._evaluate_tool_use(event)
    assert decision["required"] is True
    assert "rm" in decision["reason"].lower() or "destructive" in decision["reason"].lower()
    assert decision["can_proceed"] is False


def test_evaluate_tool_use_git_push_disabled(monkeypatch):
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_SHELL_TOOL", False)
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_GIT_PUSH", False)
    client = OpenCodeClient()
    event = {
        "type": "tool_use",
        "sessionID": "ses_abc",
        "part": {
            "tool": "shell",
            "state": {"input": {"command": "git push origin main"}},
        },
    }
    decision = client._evaluate_tool_use(event)
    assert decision["required"] is True
    assert decision["can_proceed"] is False


def test_evaluate_tool_use_safe_text_tool(monkeypatch):
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_SHELL_TOOL", False)
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_GIT_PUSH", False)
    client = OpenCodeClient()
    # A benign non-shell tool not in the high-risk set -> no approval.
    event = {
        "type": "tool_use",
        "sessionID": "ses_abc",
        "part": {
            "tool": "web_search",
            "state": {"input": {"query": "weather"}},
        },
    }
    decision = client._evaluate_tool_use(event)
    assert decision["required"] is False


def test_run_result_to_dict():
    r = RunResult(text="hi", status=STATUS_OK, session_id="ses_1", model="opencode/beam-free")
    d = r.to_dict()
    assert d["text"] == "hi"
    assert d["status"] == STATUS_OK
    assert d["session_id"] == "ses_1"
    assert d["approval_needed"] is False


def test_available_models_when_not_installed(monkeypatch):
    monkeypatch.setattr(oc.shutil, "which", lambda name: None)
    client = OpenCodeClient()
    assert client.is_installed() is False
    assert client.available_models() == []


def test_high_risk_tool_write_edit(monkeypatch):
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_SHELL_TOOL", False)
    monkeypatch.setattr(oc.config, "OPENCODE_ALLOW_GIT_PUSH", False)
    client = OpenCodeClient()
    for tool in ("write", "edit", "str_replace", "edit_file"):
        event = {"type": "tool_use", "sessionID": "s", "part": {"tool": tool, "state": {}}}
        decision = client._evaluate_tool_use(event)
        assert decision["required"] is True, f"{tool} should require approval"


def test_chat_rate_limited_status(monkeypatch):
    """An OpenCode error event with a rate-limit message yields
    STATUS_RATE_LIMITED rather than a generic error."""
    rate_limit_event = {
        "type": "error",
        "sessionID": "ses_abc",
        "error": {"message": "Free usage limit reached. Connect a provider."},
    }

    class FakeProc:
        def __init__(self):
            self.stdout = iter([json.dumps(rate_limit_event) + "\n"])
            self.stderr = None
            self._returncode = 0

        def poll(self):
            return None

        def wait(self, timeout=5):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    monkeypatch.setattr(oc.subprocess, "Popen", lambda *a, **k: FakeProc())
    # binary is installed.
    monkeypatch.setattr(oc.shutil, "which", lambda name: "/usr/bin/opencode")

    client = OpenCodeClient(model="openai/gpt-5.6-sol")
    result = client.chat([{"role": "user", "content": "hi"}], timeout=10)
    assert result.status == STATUS_RATE_LIMITED
    assert "rate limit" in result.error.lower()


def test_test_connection_not_installed(monkeypatch):
    monkeypatch.setattr(oc.shutil, "which", lambda name: None)
    client = OpenCodeClient()
    result = client.test_connection()
    assert result["ok"] is False
    assert result["installed"] is False
    assert result["error"]


def test_test_connection_ok(monkeypatch):
    monkeypatch.setattr(oc.shutil, "which", lambda name: "/usr/bin/opencode")

    class FakeResult:
        returncode = 0
        stdout = "opencode/beam-free\nopenai/gpt-5.6-sol\n"

    monkeypatch.setattr(
        oc.subprocess,
        "run",
        lambda *a, **k: FakeResult(),
    )
    client = OpenCodeClient()
    result = client.test_connection()
    assert result["ok"] is True
    assert result["installed"] is True
    assert result["online"] is True
    assert result["model_count"] == 2
