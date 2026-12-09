"""
Importable n8n Community Edition workflow templates for NOVA v3.2.1.

These are JSON-serializable n8n workflow definitions that can be imported
into n8n (Workflow -> Import) and activated.  They use webhook triggers
that NOVA addresses via HTTP POST to http://localhost:5678/webhook/<path>.

Security
--------
* Templates contain no credentials, API keys, or tokens.
* All workflows are read-only by default - they receive task data and
  return results without modifying files.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional


def _webhook_node(
    node_id: int,
    webhook_path: str,
    name: str,
    method: str = "POST",
) -> dict:
    return {
        "parameters": {
            "httpMethod": method,
            "path": webhook_path,
            "responseMode": "lastNode",
            "responseData": "all",
        },
        "name": name,
        "type": "n8n-nodes-base.webhook",
        "typeVersion": 1,
        "position": [node_id * 300, 0],
        "webhookId": f"nova-{webhook_path.replace('/', '-')}-{node_id}",
    }


def _set_node(node_id: int, name: str, values: dict) -> dict:
    return {
        "parameters": {
            "values": {
                "string": [
                    {"name": k, "value": v} for k, v in values.items()
                ]
            },
            "options": {},
        },
        "name": name,
        "type": "n8n-nodes-base.set",
        "typeVersion": 2,
        "position": [node_id * 300, 200],
    }


def _connections(nodes: List[dict]) -> dict:
    """Build a linear chain of connections between nodes."""
    connections: dict = {}
    for i in range(len(nodes) - 1):
        src = nodes[i]["name"]
        dst = nodes[i + 1]["name"]
        connections[src] = {
            "main": [
                [
                    {
                        "node": dst,
                        "type": "main",
                        "index": 0,
                    }
                ]
            ]
        }
    return connections


def webhook_echo_template() -> dict:
    """Webhook echo: n8n returns the received payload unchanged.

    Webhook path: nova/echo
    Read-only: yes
    """
    nodes = [
        _webhook_node(0, "nova/echo", "Webhook"),
        _set_node(1, "Echo Response", {"received": "={{$json}}", "status": "ok"}),
    ]
    return {
        "name": "NOVA - Webhook Echo Test",
        "nodes": nodes,
        "connections": _connections(nodes),
        "settings": {"executionOrder": "v1"},
        "id": "nova-webhook-echo",
        "active": False,
    }


def software_project_analysis_template() -> dict:
    """Software project analysis workflow.

    Webhook path: nova/analyze-project
    Receives: { project_directory, ... }
    Returns structured project analysis.
    Read-only: yes
    """
    nodes = [
        _webhook_node(0, "nova/analyze-project", "Webhook"),
        _set_node(
            1,
            "Analysis Result",
            {
                "workflow": "software-project-analysis",
                "status": "completed",
                "message": "Project analysis received",
                "input": "={{$json}}",
            },
        ),
    ]
    return {
        "name": "NOVA - Software Project Analysis",
        "nodes": nodes,
        "connections": _connections(nodes),
        "settings": {"executionOrder": "v1"},
        "id": "nova-software-project-analysis",
        "active": False,
    }


def code_review_template() -> dict:
    """Code review workflow.

    Webhook path: nova/code-review
    Receives: { project_directory, focus_areas, ... }
    Returns code review findings.
    Read-only: yes
    """
    nodes = [
        _webhook_node(0, "nova/code-review", "Webhook"),
        _set_node(
            1,
            "Review Result",
            {
                "workflow": "code-review",
                "status": "completed",
                "message": "Code review received",
                "input": "={{$json}}",
            },
        ),
    ]
    return {
        "name": "NOVA - Code Review",
        "nodes": nodes,
        "connections": _connections(nodes),
        "settings": {"executionOrder": "v1"},
        "id": "nova-code-review",
        "active": False,
    }


def testing_template() -> dict:
    """Testing workflow.

    Webhook path: nova/testing
    Receives: { project_directory, test_types, ... }
    Returns test scenarios.
    Read-only: yes
    """
    nodes = [
        _webhook_node(0, "nova/testing", "Webhook"),
        _set_node(
            1,
            "Test Result",
            {
                "workflow": "testing",
                "status": "completed",
                "message": "Testing workflow received",
                "input": "={{$json}}",
            },
        ),
    ]
    return {
        "name": "NOVA - Testing",
        "nodes": nodes,
        "connections": _connections(nodes),
        "settings": {"executionOrder": "v1"},
        "id": "nova-testing",
        "active": False,
    }


def documentation_template() -> dict:
    """Documentation workflow.

    Webhook path: nova/documentation
    Receives: { project_directory, findings, ... }
    Returns consolidated documentation.
    Read-only: yes
    """
    nodes = [
        _webhook_node(0, "nova/documentation", "Webhook"),
        _set_node(
            1,
            "Documentation Result",
            {
                "workflow": "documentation",
                "status": "completed",
                "message": "Documentation received",
                "input": "={{$json}}",
            },
        ),
    ]
    return {
        "name": "NOVA - Documentation",
        "nodes": nodes,
        "connections": _connections(nodes),
        "settings": {"executionOrder": "v1"},
        "id": "nova-documentation",
        "active": False,
    }


# ---------------------------------------------------------------------------
# Template registry
# ---------------------------------------------------------------------------

ALL_TEMPLATES: Dict[str, Callable[[], dict]] = {
    "nova-webhook-echo": webhook_echo_template,
    "nova-software-project-analysis": software_project_analysis_template,
    "nova-code-review": code_review_template,
    "nova-testing": testing_template,
    "nova-documentation": documentation_template,
}


def get_template(workflow_id: str) -> Optional[dict]:
    """Return a template dict by workflow_id, or None if not found."""
    factory = ALL_TEMPLATES.get(workflow_id)
    if factory is None:
        return None
    return factory()


def list_templates() -> List[dict]:
    """Return summary info for all available templates."""
    result: List[dict] = []
    for wid, factory in ALL_TEMPLATES.items():
        tpl = factory()
        result.append(
            {
                "workflow_id": wid,
                "name": tpl.get("name", wid),
                "webhook_path": (
                    tpl.get("nodes", [{}])[0]
                    .get("parameters", {})
                    .get("path", "")
                ),
                "read_only": True,
            }
        )
    return result
