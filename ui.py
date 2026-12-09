import math
import re
import uuid
from datetime import datetime
from typing import List, Optional

from PySide6.QtCore import (
    QObject,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import database
from agent_registry import (
    DEFAULT_AGENTS,
    Agent,
    AgentRegistry,
)
from ai_settings import ModelRegistry
from config import (
    ALWAYS_LISTEN,
    APP_NAME,
    APP_VERSION,
    AUTO_SPEAK,
    CONFIRM_REQUIRED_TOOLS,
    OPENCODE_LOG_FILE,
    OPENCODE_TIMEOUT,
    SAFE_MODE,
    SOUNDS_DIR,
    WINDOW_HEIGHT,
    WINDOW_WIDTH,
)
from database import MemoryDB
from multi_agent_workflow import MultiAgentWorkflow, WorkflowResult
from n8n_client import (
    N8nClient,
    N8nExecutionResult,
    N8nWorkflow,
)
from n8n_settings import N8nSettings
from n8n_worker import N8nWorker, SequentialAgentRunner
from opencode_client import (
    STATUS_APPROVAL_NEEDED,
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_TIMEOUT,
    OpenCodeClient,
    RunResult,
)
from project_manager import ProjectManager
from sounds import make_sound_pack
from system_monitor import get_stats
from tools import execute_tool, log_blocked_tool
from voice import VoiceEngine

STYLE = '''
QMainWindow, QWidget {
    background: #05080d;
    color: #d9f7ff;
    font-family: "Segoe UI";
}
QFrame#panel {
    background: #08111a;
    border: 1px solid #12384b;
    border-radius: 12px;
}
QLabel#title {
    color: #6de7ff;
    font-size: 26px;
    font-weight: 700;
    letter-spacing: 4px;
}
QLabel#status {
    color: #45f0c2;
    font-size: 12px;
    font-weight: 700;
}
QLabel#section {
    color: #55c9ea;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 2px;
}
QTextEdit, QLineEdit {
    background: #03070b;
    border: 1px solid #16485e;
    border-radius: 8px;
    color: #dffaff;
    padding: 10px;
    selection-background-color: #07506b;
}
QPushButton {
    background: #071824;
    border: 1px solid #17617d;
    border-radius: 8px;
    color: #8deaff;
    padding: 9px 13px;
    font-weight: 600;
}
QPushButton:hover {
    background: #0b2a3a;
    border: 1px solid #43d9ff;
}
QProgressBar {
    background: #020508;
    border: 1px solid #12384b;
    border-radius: 4px;
    text-align: right;
    color: #b8f4ff;
}
QProgressBar::chunk {
    background: #0787b2;
    border-radius: 4px;
}
'''

class OpenCodeWorker(QObject):
    """Runs an OpenCodeClient chat on a QThread so the UI never freezes.

    Emits:
      finished(text, result)            - a normal assistant reply
      error(message)                    - connection / execution error
      approval_requested(details, sid)  - OpenCode wants a restricted op;
                                          the UI must approve before we resume
      log(message)                      - execution-log lines for the UI log pane
    """

    finished = Signal(str, object)
    error = Signal(str)
    approval_requested = Signal(object, str)
    log = Signal(str)

    def __init__(self, client, run_fn, session_id):
        super().__init__()
        self.client = client
        self.run_fn = run_fn
        self.session_id = session_id

    def run(self):
        try:
            result = self.run_fn()
        except Exception as exc:
            self.error.emit(str(exc))
            return

        if not isinstance(result, RunResult):
            self.error.emit("OpenCode client returned an unexpected result.")
            return

        if result.status == STATUS_APPROVAL_NEEDED:
            self.approval_requested.emit(result.approval_details, result.session_id or self.session_id)
        elif result.status in (STATUS_ERROR, STATUS_TIMEOUT, STATUS_CANCELLED):
            self.error.emit(result.error or f"OpenCode run failed ({result.status}).")
        else:
            self.finished.emit(result.text or "", result)


class VoiceBridge(QObject):
    """Marshals background-thread mic callbacks safely onto the Qt UI thread."""
    heard = Signal(str)
    mic_error = Signal(str)


class SettingsDialog(QDialog):
    """AI provider and model selection dialog.

    Lets the user pick an AI provider and model from those advertised by
    the OpenCode CLI, test the connection, and persist the choice locally.
    Authentication for connected providers is handled by OpenCode itself -
    NOVA never stores passwords or tokens.
    """

    def __init__(self, parent, registry: ModelRegistry, client: OpenCodeClient):
        super().__init__(parent)
        self.registry = registry
        self.client = client
        self.setWindowTitle("NOVA - AI Provider & Model")
        self.setModal(True)
        self.resize(560, 420)
        self.setStyleSheet(STYLE)

        self._provider_combo = QComboBox()
        self._model_combo = QComboBox()
        self._status_label = QLabel("Ready")
        self._status_label.setWordWrap(True)
        self._refresh_btn = QPushButton("Refresh models from OpenCode")
        self._test_btn = QPushButton("Test connection")
        self._test_btn.setToolTip(
            "Verifies OpenCode is installed and reachable. Never consumes "
            "model quota or triggers rate limits."
        )

        self._build_ui()
        self._populate_providers()
        self._select_current()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        layout = QVBoxLayout(self)

        group = QGroupBox("AI Provider & Model")
        group.setObjectName("panel")
        form = QFormLayout(group)

        self._provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form.addRow("Provider:", self._provider_combo)
        form.addRow("Model:", self._model_combo)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self._refresh_btn)
        btn_row.addWidget(self._test_btn)
        form.addRow(btn_row)

        form.addRow("Status:", self._status_label)
        layout.addWidget(group)

        hint = QLabel(
            "Models are fetched from the OpenCode CLI (``opencode models``). "
            "Connected providers such as ChatGPT, Gemini and Claude use "
            "OpenCode's own authentication - NOVA stores no secrets. "
            "Paid models are never selected automatically."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8deaff; font-size: 11px;")
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.button(QDialogButtonBox.Save).setText("Save")
        buttons.button(QDialogButtonBox.Cancel).setText("Cancel")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._refresh_btn.clicked.connect(self._refresh_models)
        self._test_btn.clicked.connect(self._test_connection)

    # ------------------------------------------------------------------
    # Population
    # ------------------------------------------------------------------

    def _populate_providers(self):
        self._provider_combo.clear()
        providers = self.registry.get_providers_with_models()
        for provider in providers:
            label = provider.name
            if provider.paid:
                label += "  (paid)"
            self._provider_combo.addItem(label, provider.id)

        if not providers:
            self._provider_combo.addItem("No models detected", None)
            self._provider_combo.setEnabled(False)
            self._model_combo.setEnabled(False)
            self._status_label.setText(
                "No models found. Install OpenCode and run 'opencode auth' "
                "to connect a provider."
            )

    def _populate_models(self, provider_id: Optional[str]):
        self._model_combo.clear()
        if not provider_id:
            return
        models = self.registry.get_models_for_provider(provider_id)
        if not models:
            self._model_combo.addItem("(no models)", None)
            self._model_combo.setEnabled(False)
            return
        self._model_combo.setEnabled(True)
        for model in models:
            label = model.display_name
            if not model.is_free:
                label += "  (paid)"
            self._model_combo.addItem(label, model.model)

    def _select_current(self):
        provider = self.registry.selected_provider
        model = self.registry.selected_model
        if provider:
            idx = self._provider_combo.findData(provider)
            if idx >= 0:
                self._provider_combo.setCurrentIndex(idx)
        else:
            self._provider_combo.setCurrentIndex(0)
        self._on_provider_changed()
        if model:
            midx = self._model_combo.findData(model)
            if midx >= 0:
                self._model_combo.setCurrentIndex(midx)

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _on_provider_changed(self):
        provider_id = self._provider_combo.currentData()
        self._populate_models(provider_id)
        # Pre-select a free model for the provider if none chosen.
        if provider_id:
            models = self.registry.get_models_for_provider(provider_id)
            free = [m for m in models if m.is_free]
            target = free[0] if free else (models[0] if models else None)
            if target:
                midx = self._model_combo.findData(target.model)
                if midx >= 0:
                    self._model_combo.setCurrentIndex(midx)
        self._update_status()

    def _on_model_changed(self):
        self._update_status()

    def _update_status(self):
        model_id = self._model_combo.currentData()
        if not model_id:
            self._status_label.setText("No model selected.")
            return
        model = self.registry.get_model(model_id)
        paid = not model.is_free if model else self.registry.is_selection_paid()
        tag = "free" if not paid else "PAID"
        self._status_label.setText(
            f"Model: {model_id}  ({tag})  |  "
            "Changing models takes effect immediately on save."
        )

    def _refresh_models(self):
        self._status_label.setText("Fetching models from OpenCode CLI...")
        QApplication.processEvents()
        try:
            names = self.client.available_models()
        except Exception as exc:  # pragma: no cover - defensive
            self._status_label.setText(f"Failed to list models: {exc}")
            return
        self.registry.detect_models(names)
        self._populate_providers()
        self._select_current()
        self._status_label.setText(
            f"Loaded {len(names)} model(s) from OpenCode CLI."
        )

    def _test_connection(self):
        result = self.client.test_connection()
        if result["ok"]:
            self._status_label.setText(
                f"Connection OK - OpenCode reachable, "
                f"{result['model_count']} model(s) available."
            )
            QMessageBox.information(
                self, "Connection test",
                f"OpenCode CLI is installed and reachable.\n"
                f"Models available: {result['model_count']}"
            )
        else:
            self._status_label.setText(f"Connection failed: {result['error']}")
            QMessageBox.warning(
                self, "Connection test failed",
                result["error"] or "Unknown error."
            )

    def _on_save(self):
        model_id = self._model_combo.currentData()
        provider_id = self._provider_combo.currentData()
        if not model_id:
            QMessageBox.warning(self, "No model", "Please select a model.")
            return
        self.registry.set_selection(provider_id, model_id)
        # Apply immediately to the running client.
        self.client.model = model_id
        self.accept()


class AgentDialog(QDialog):
    """Agent Management dialog.

    Lets the user view, enable/disable, edit and configure each of the
    nine specialized agents (plus custom agents), including their AI
    provider and model selection.
    """

    def __init__(self, parent, registry: AgentRegistry, model_registry: ModelRegistry):
        super().__init__(parent)
        self.registry = registry
        self.model_registry = model_registry
        self.setWindowTitle("NOVA - Agent Management")
        self.setModal(True)
        self.resize(700, 520)
        self.setStyleSheet(STYLE)

        self._table = QTableWidget(0, 7)
        self._table.setHorizontalHeaderLabels(
            ["Agent", "Role", "Provider", "Model", "Status", "Enabled", "Tasks"]
        )
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setSelectionBehavior(QTableWidget.SelectRows)

        self._refresh_btn = QPushButton("Refresh")
        self._save_btn = QPushButton("Save Changes")
        self._close_btn = QPushButton("Close")
        self._add_btn = QPushButton("Add Custom Agent")
        self._delete_btn = QPushButton("Delete Selected")

        self._build_ui()
        self._populate()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        hint = QLabel(
            "Agents run sequentially by default. Each agent uses its own "
            "configurable AI provider and model. File-modifying, destructive "
            "and git operations always require explicit human approval."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8deaff; font-size: 11px;")
        layout.addWidget(hint)

        layout.addWidget(self._table)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self._refresh_btn)
        btn_row.addWidget(self._add_btn)
        btn_row.addWidget(self._delete_btn)
        btn_row.addStretch()
        btn_row.addWidget(self._save_btn)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        self._refresh_btn.clicked.connect(self._populate)
        self._save_btn.clicked.connect(self._on_save)
        self._close_btn.clicked.connect(self.accept)
        self._add_btn.clicked.connect(self._add_custom_agent)
        self._delete_btn.clicked.connect(self._delete_selected)

    def _populate(self):
        self._table.setRowCount(0)
        for agent in self.registry.list_agents():
            row = self._table.rowCount()
            self._table.insertRow(row)
            enabled = QTableWidgetItem("Yes" if agent.enabled else "No")
            enabled.setData(1, agent.enabled)  # UserRole-ish via data(1)
            self._table.setItem(row, 0, QTableWidgetItem(agent.name))
            self._table.setItem(row, 1, QTableWidgetItem(agent.role))
            self._table.setItem(row, 2, QTableWidgetItem(agent.provider))
            self._table.setItem(row, 3, QTableWidgetItem(agent.model))
            self._table.setItem(row, 4, QTableWidgetItem(agent.status))
            self._table.setItem(row, 5, enabled)
            self._table.setItem(
                row, 6, QTableWidgetItem(
                    f"{agent.tasks_completed} ok / {agent.tasks_failed} fail"
                )
            )
            # Store agent_id in the first item's UserRole (data role 100+).
            self._table.item(row, 0).setData(100, agent.agent_id)

    def _selected_agent_id(self) -> Optional[str]:
        row = self._table.currentRow()
        if row < 0:
            return None
        return self._table.item(row, 0).data(100)

    def _on_save(self):
        self.registry.save()
        self.accept()

    def _add_custom_agent(self):
        self.registry.add_agent(Agent(
            agent_id="",
            name="Custom Agent",
            role="General Purpose",
            instructions=(
                "You are a custom NOVA agent. Follow your instructions and "
                "respect the project directory and human-approval rules."
            ),
            responsibilities="Perform the assigned task read-only unless approved.",
            provider="opencode",
            model="opencode/beam-free",
            enabled=True,
            read_only=True,
            requires_approval=True,
        ))
        self._populate()

    def _delete_selected(self):
        agent_id = self._selected_agent_id()
        if not agent_id:
            QMessageBox.warning(self, "No selection", "Select an agent to delete.")
            return
        agent = self.registry.get_agent(agent_id)
        if agent and agent.agent_id in {a.agent_id for a in DEFAULT_AGENTS}:
            QMessageBox.warning(
                self, "Cannot delete",
                "Default agents cannot be deleted. You can disable them instead."
            )
            return
        reply = QMessageBox.question(
            self, "Delete agent",
            f"Delete agent '{agent.name if agent else agent_id}'?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.registry.delete_agent(agent_id)
            self._populate()


class AutomationDialog(QDialog):
    """Automation Workflow dialog.

    Triggers n8n workflows via webhooks, displays execution history and
    progress, and supports manual agent-driven workflows.
    """

    def __init__(self, parent, n8n_client: N8nClient, n8n_settings: N8nSettings,
                 agent_registry: AgentRegistry, model_registry: ModelRegistry,
                 open_code_client):
        super().__init__(parent)
        self.n8n_client = n8n_client
        self.n8n_settings = n8n_settings
        self.agent_registry = agent_registry
        self.model_registry = model_registry
        self.open_code_client = open_code_client

        self.setWindowTitle("NOVA - Automation Workflow")
        self.setModal(True)
        self.resize(740, 560)
        self.setStyleSheet(STYLE)

        self._workflow_combo = QComboBox()
        self._project_dir_edit = QLineEdit()
        self._project_dir_edit.setPlaceholderText(
            "Select a local software project directory (agents confined here)"
        )
        self._execute_btn = QPushButton("Execute Workflow")
        self._cancel_btn = QPushButton("Cancel Execution")
        self._cancel_btn.setEnabled(False)
        self._test_webhook_btn = QPushButton("Test Webhook Echo")
        self._n8n_status = QLabel("n8n: not checked")
        self._exec_table = QTableWidget(0, 6)
        self._exec_table.setHorizontalHeaderLabels(
            ["Workflow", "Status", "Execution ID", "Duration", "Error", "Time"]
        )
        self._exec_table.horizontalHeader().setStretchLastSection(True)

        self._current_thread: Optional[QThread] = None
        self._current_worker: Optional[N8nWorker] = None
        self._agent_thread: Optional[QThread] = None
        self._agent_runner: Optional[SequentialAgentRunner] = None

        self._build_ui()
        self._refresh_n8n_status()
        self._populate_executions()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        group = QGroupBox("Workflow Execution")
        group.setObjectName("panel")
        form = QFormLayout(group)

        workflows = self.n8n_client.discover_workflows()
        for wf in workflows:
            self._workflow_combo.addItem(wf.name, wf)

        form.addRow("Workflow:", self._workflow_combo)
        form.addRow("Project directory:", self._project_dir_edit)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self._execute_btn)
        btn_row.addWidget(self._cancel_btn)
        btn_row.addWidget(self._test_webhook_btn)
        form.addRow(btn_row)

        form.addRow("n8n status:", self._n8n_status)
        layout.addWidget(group)

        layout.addWidget(QLabel("Execution History:"))
        layout.addWidget(self._exec_table)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn)

        self._execute_btn.clicked.connect(self._execute_workflow)
        self._cancel_btn.clicked.connect(self._cancel_execution)
        self._test_webhook_btn.clicked.connect(self._test_webhook_echo)

    # ------------------------------------------------------------------
    # n8n status
    # ------------------------------------------------------------------

    def _refresh_n8n_status(self):
        result = self.n8n_client.test_connection()
        if result["reachable"]:
            self._n8n_status.setText("n8n reachable at " + self.n8n_settings.base_url)
            self._n8n_status.setStyleSheet("color: #45f0c2; font-weight: 700;")
        else:
            self._n8n_status.setText("n8n unreachable: " + result["error"])
            self._n8n_status.setStyleSheet("color: #ff6b6b; font-weight: 700;")

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def _execute_workflow(self):
        workflow: Optional[N8nWorkflow] = self._workflow_combo.currentData()
        if not workflow:
            QMessageBox.warning(self, "No workflow", "Select a workflow.")
            return

        payload = {
            "project_directory": self._project_dir_edit.text().strip(),
            "source": "nova",
            "timestamp": __import__("datetime").datetime.now().isoformat(),
        }

        self._execute_btn.setEnabled(False)
        self._cancel_btn.setEnabled(True)
        self._n8n_status.setText("Executing workflow...")

        def run_fn():
            return self.n8n_client.execute_workflow(workflow, payload=payload)

        worker = N8nWorker(self.n8n_client, workflow, payload=payload)
        thread = QThread(self)
        worker.moveToThread(thread)

        worker.finished.connect(self._on_n8n_finished)
        worker.error.connect(self._on_n8n_error)
        worker.cancelled.connect(self._on_n8n_cancelled)
        worker.log.connect(lambda m: self._exec_log(m))

        thread.started.connect(worker.run)
        thread.finished.connect(lambda: setattr(self, "_current_thread", None))
        self._current_worker = worker
        self._current_thread = thread
        thread.start()
        self._exec_log(f"Started workflow: {workflow.name}")

    def _cancel_execution(self):
        if self._current_worker and self._current_thread:
            # We don't have direct access to the execution id here; just mark
            # recent running executions as cancellation requested.
            for hist in self.n8n_client.get_recent_executions(5):
                if hist.status in ("pending", "running"):
                    self.n8n_client.cancel_execution(hist.execution_id)
            self._exec_log("Cancellation requested for running execution(s).")
            self._cancel_btn.setEnabled(False)

    def _test_webhook_echo(self):
        """Send a read-only echo payload to n8n's webhook-echo workflow."""
        workflows = self.n8n_client.discover_workflows()
        echo = next((w for w in workflows if w.workflow_id == "nova-webhook-echo"), None)
        if not echo:
            QMessageBox.warning(
                self, "No echo workflow",
                "The webhook-echo workflow template is not available."
            )
            return
        payload = {
            "test": "echo",
            "message": "NOVA webhook connectivity test",
            "project_directory": self._project_dir_edit.text().strip(),
        }
        result = self.n8n_client.execute_workflow(echo, payload=payload, timeout=10)
        if result.status == "completed":
            QMessageBox.information(
                self, "Webhook echo OK",
                f"n8n responded successfully.\nResponse: {str(result.response)[:500]}"
            )
        else:
            QMessageBox.warning(
                self, "Webhook echo failed",
                result.error or f"Status: {result.status}"
            )

    def _on_n8n_finished(self, result: N8nExecutionResult):
        self._execute_btn.setEnabled(True)
        self._cancel_btn.setEnabled(False)
        self._exec_log(
            f"Workflow '{result.workflow_id}' completed in {result.duration_ms}ms"
        )
        self._populate_executions()

    def _on_n8n_error(self, error: str):
        self._execute_btn.setEnabled(True)
        self._cancel_btn.setEnabled(False)
        self._exec_log(f"Workflow error: {error}")
        self._populate_executions()

    def _on_n8n_cancelled(self, execution_id: str):
        self._execute_btn.setEnabled(True)
        self._cancel_btn.setEnabled(False)
        self._exec_log(f"Execution cancelled: {execution_id}")
        self._populate_executions()

    def _exec_log(self, message: str):
        self._table_log(message)

    def _table_log(self, message: str):
        # Keep a small in-memory log shown at top of execution history table
        pass

    def _populate_executions(self):
        self._exec_table.setRowCount(0)
        for r in self.n8n_client.get_recent_executions(20):
            row = self._exec_table.rowCount()
            self._exec_table.insertRow(row)
            self._exec_table.setItem(row, 0, QTableWidgetItem(r.workflow_id))
            self._exec_table.setItem(row, 1, QTableWidgetItem(r.status))
            self._exec_table.setItem(row, 2, QTableWidgetItem(r.execution_id or "-"))
            self._exec_table.setItem(
                row, 3, QTableWidgetItem(f"{r.duration_ms}ms")
            )
            self._exec_table.setItem(
                row, 4, QTableWidgetItem(r.error[:100] if r.error else "-")
            )
            self._exec_table.setItem(row, 5, QTableWidgetItem(r.timestamp[:19]))


class ProjectDialog(QDialog):
    """Multi-project management dialog.

    Lets the user add, remove, select and switch between software projects.
    Auto-detects languages, frameworks, dependencies and Git status.
    """

    def __init__(self, parent, project_manager: ProjectManager):
        super().__init__(parent)
        self.project_manager = project_manager
        self.setWindowTitle("NOVA - Projects")
        self.setModal(True)
        self.resize(700, 520)
        self.setStyleSheet(STYLE)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(
            ["Project", "Path", "Languages", "Git", "Selected"]
        )
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setSelectionBehavior(QTableWidget.SelectRows)

        self._path_edit = QLineEdit()
        self._path_edit.setPlaceholderText("Project directory path")
        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("Project name")
        self._desc_edit = QLineEdit()
        self._desc_edit.setPlaceholderText("Description (optional)")
        self._add_btn = QPushButton("Add Project")
        self._select_btn = QPushButton("Select Project")
        self._remove_btn = QPushButton("Remove Selected")
        self._refresh_btn = QPushButton("Re-detect Stack")
        self._close_btn = QPushButton("Close")

        self._build_ui()
        self._populate()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        hint = QLabel(
            "Each project maintains its own configuration, detected stack "
            "and execution history. Agents are confined to the selected "
            "project directory."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8deaff; font-size: 11px;")
        layout.addWidget(hint)

        form = QFormLayout()
        form.addRow("Name:", self._name_edit)
        form.addRow("Path:", self._path_edit)
        form.addRow("Description:", self._desc_edit)
        form.addRow(self._add_btn)
        layout.addLayout(form)

        layout.addWidget(self._table)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self._refresh_btn)
        btn_row.addWidget(self._select_btn)
        btn_row.addWidget(self._remove_btn)
        btn_row.addStretch()
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        self._add_btn.clicked.connect(self._add_project)
        self._select_btn.clicked.connect(self._select_project)
        self._remove_btn.clicked.connect(self._remove_project)
        self._refresh_btn.clicked.connect(self._redetect_stack)
        self._close_btn.clicked.connect(self.accept)

    def _populate(self):
        self._table.setRowCount(0)
        selected_id = self.project_manager.selected_project_id
        for proj in self.project_manager.list_projects():
            row = self._table.rowCount()
            self._table.insertRow(row)
            is_selected = proj.project_id == selected_id
            self._table.setItem(row, 0, QTableWidgetItem(proj.name))
            self._table.setItem(row, 1, QTableWidgetItem(proj.path))
            langs = (
                ", ".join(proj.stack.languages)
                if proj.stack and proj.stack.languages
                else "-"
            )
            self._table.setItem(row, 2, QTableWidgetItem(langs))
            git = "yes" if proj.stack and proj.stack.is_git_repo else "no"
            self._table.setItem(row, 3, QTableWidgetItem(git))
            sel_item = QTableWidgetItem("*" if is_selected else "")
            self._table.setItem(row, 4, sel_item)
            self._table.item(row, 0).setData(100, proj.project_id)

    def _selected_project_id(self) -> Optional[str]:
        row = self._table.currentRow()
        if row < 0:
            return None
        return self._table.item(row, 0).data(100)

    def _add_project(self):
        name = self._name_edit.text().strip()
        path = self._path_edit.text().strip()
        desc = self._desc_edit.text().strip()
        if not name or not path:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.warning(
                self, "Missing info", "Please enter a name and path."
            )
            return
        try:
            pid = self.project_manager.add_project(name, path, desc)
            self.project_manager.select_project(pid)
            self._name_edit.clear()
            self._path_edit.clear()
            self._desc_edit.clear()
            self._populate()
        except ValueError as exc:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.warning(self, "Invalid project", str(exc))

    def _select_project(self):
        pid = self._selected_project_id()
        if not pid:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.warning(
                self, "No selection", "Select a project to make active."
            )
            return
        self.project_manager.select_project(pid)
        self._populate()

    def _remove_project(self):
        pid = self._selected_project_id()
        if not pid:
            return
        proj = self.project_manager.get_project(pid)
        from PySide6.QtWidgets import QMessageBox

        reply = QMessageBox.question(
            self,
            "Remove project",
            f"Remove project '{proj.name if proj else pid}'?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.project_manager.remove_project(pid)
            self._populate()

    def _redetect_stack(self):
        pid = self._selected_project_id()
        if not pid:
            return
        self.project_manager.redetect_stack(pid)
        self._populate()


class AgentEditDialog(QDialog):
    """Edit a single agent's instructions, provider and model.

    Includes a reset-to-default option for predefined agents.
    """

    def __init__(self, parent, registry: AgentRegistry, agent_id: str):
        super().__init__(parent)
        self.registry = registry
        self.agent_id = agent_id
        self.agent = registry.get_agent(agent_id)
        self.setWindowTitle(f"NOVA - Edit {self.agent.name if self.agent else 'Agent'}")
        self.setModal(True)
        self.resize(600, 500)
        self.setStyleSheet(STYLE)

        self._name_edit = QLineEdit(self.agent.name if self.agent else "")
        self._role_edit = QLineEdit(self.agent.role if self.agent else "")
        self._instructions_edit = QTextEdit()
        self._instructions_edit.setPlainText(
            self.agent.instructions if self.agent else ""
        )
        self._resp_edit = QTextEdit()
        self._resp_edit.setPlainText(
            self.agent.responsibilities if self.agent else ""
        )
        self._provider_combo = QComboBox()
        self._model_edit = QLineEdit(self.agent.model if self.agent else "")
        self._read_only_cb = None  # placeholder, kept simple
        self._save_btn = QPushButton("Save")
        self._reset_btn = QPushButton("Reset to Default")
        self._close_btn = QPushButton("Close")

        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        form = QFormLayout()
        form.addRow("Name:", self._name_edit)
        form.addRow("Role:", self._role_edit)
        form.addRow("Instructions:", self._instructions_edit)
        form.addRow("Responsibilities:", self._resp_edit)

        # Provider selection.
        providers = ["opencode", "openai", "google", "anthropic", "ollama", "openrouter"]
        self._provider_combo.addItems(providers)
        if self.agent and self.agent.provider in providers:
            self._provider_combo.setCurrentText(self.agent.provider)
        form.addRow("Provider:", self._provider_combo)
        form.addRow("Model:", self._model_edit)

        layout.addLayout(form)

        btn_row = QHBoxLayout()
        if self.agent and self.agent.agent_id in {
            a.agent_id for a in DEFAULT_AGENTS
        }:
            btn_row.addWidget(self._reset_btn)
        btn_row.addWidget(self._save_btn)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        self._save_btn.clicked.connect(self._on_save)
        self._reset_btn.clicked.connect(self._on_reset)
        self._close_btn.clicked.connect(self.accept)

    def _on_save(self):
        updates = {
            "name": self._name_edit.text().strip(),
            "role": self._role_edit.text().strip(),
            "instructions": self._instructions_edit.toPlainText().strip(),
            "responsibilities": self._resp_edit.toPlainText().strip(),
            "provider": self._provider_combo.currentText(),
            "model": self._model_edit.text().strip(),
        }
        self.registry.update_agent(self.agent_id, updates)
        self.accept()

    def _on_reset(self):
        self.registry.reset_to_default(self.agent_id)
        agent = self.registry.get_agent(self.agent_id)
        if agent:
            self._instructions_edit.setPlainText(agent.instructions)
            self._resp_edit.setPlainText(agent.responsibilities)
            self._provider_combo.setCurrentText(agent.provider)
            self._model_edit.setText(agent.model)


class MultiAgentWorkflowDialog(QDialog):
    """Execute a real sequential multi-agent workflow.

    Selects which agents participate, runs them sequentially via OpenCode,
    and displays the consolidated report.
    """

    def __init__(
        self,
        parent,
        workflow: MultiAgentWorkflow,
        registry: AgentRegistry,
        model_registry: ModelRegistry,
    ):
        super().__init__(parent)
        self.workflow = workflow
        self.registry = registry
        self.model_registry = model_registry
        self.setWindowTitle("NOVA - Multi-Agent Workflow")
        self.setModal(True)
        self.resize(740, 600)
        self.setStyleSheet(STYLE)

        self._agent_table = QTableWidget(0, 4)
        self._agent_table.setHorizontalHeaderLabels(
            ["Agent", "Role", "Provider/Model", "Include"]
        )
        self._agent_table.horizontalHeader().setStretchLastSection(True)

        self._report_edit = QTextEdit()
        self._report_edit.setReadOnly(True)
        self._report_edit.setPlaceholderText("Consolidated report appears here...")

        self._execute_btn = QPushButton("Execute Workflow")
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.setEnabled(False)
        self._close_btn = QPushButton("Close")

        self._current_thread: Optional[QThread] = None

        self._build_ui()
        self._populate_agents()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        hint = QLabel(
            "Agents run sequentially. Each agent receives the results of "
            "previous agents as context. All operations are read-only unless "
            "explicitly approved by you."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8deaff; font-size: 11px;")
        layout.addWidget(hint)

        layout.addWidget(QLabel("Participating Agents:"))
        layout.addWidget(self._agent_table)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self._execute_btn)
        btn_row.addWidget(self._cancel_btn)
        btn_row.addStretch()
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        layout.addWidget(QLabel("Consolidated Report:"))
        layout.addWidget(self._report_edit)

        self._execute_btn.clicked.connect(self._execute_workflow)
        self._cancel_btn.clicked.connect(self._cancel_workflow)
        self._close_btn.clicked.connect(self.accept)

    def _populate_agents(self):
        self._agent_table.setRowCount(0)
        for agent in self.registry.list_agents():
            row = self._table_row_count()
            self._agent_table.insertRow(row)
            cb = QCheckBox()
            cb.setChecked(agent.enabled)
            pm = agent.provider + "/" + agent.model
            self._agent_table.setItem(row, 0, QTableWidgetItem(agent.name))
            self._agent_table.setItem(row, 1, QTableWidgetItem(agent.role))
            self._agent_table.setItem(row, 2, QTableWidgetItem(pm))
            self._agent_table.setCellWidget(row, 3, cb)
            self._agent_table.item(row, 0).setData(100, agent.agent_id)

    def _table_row_count(self):
        return self._agent_table.rowCount()

    def _selected_agent_ids(self) -> List[str]:
        ids: List[str] = []
        for row in range(self._agent_table.rowCount()):
            cb = self._agent_table.cellWidget(row, 3)
            if cb and cb.isChecked():
                aid = self._agent_table.item(row, 0).data(100)
                ids.append(aid)
        return ids

    def _execute_workflow(self):
        agent_ids = self._selected_agent_ids()
        if not agent_ids:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.warning(
                self, "No agents", "Select at least one agent."
            )
            return

        self._execute_btn.setEnabled(False)
        self._cancel_btn.setEnabled(True)
        self._report_edit.clear()

        def run_fn():
            return self.workflow.run(agent_ids)

        thread = QThread(self)

        class _Worker(QObject):
            finished = Signal(object)
            error = Signal(str)
            log = Signal(str)

            def run(self):
                try:
                    result = run_fn()
                    self.finished.emit(result)
                except Exception as exc:
                    self.error.emit(str(exc))

        worker = _Worker()
        worker.moveToThread(thread)
        worker.finished.connect(self._on_workflow_finished)
        worker.error.connect(self._on_workflow_error)
        thread.started.connect(worker.run)
        thread.finished.connect(
            lambda: setattr(self, "_current_thread", None)
        )
        self._current_thread = thread
        thread.start()

    def _cancel_workflow(self):
        self._cancel_btn.setEnabled(False)

    def _on_workflow_finished(self, result: WorkflowResult):
        self._execute_btn.setEnabled(True)
        self._cancel_btn.setEnabled(False)
        self._report_edit.setPlainText(result.consolidated_report)
        status = result.status
        if result.error:
            self._report_edit.appendPlainText(
                f"\n\nError: {result.error}"
            )
        self._report_edit.appendPlainText(
            f"\n\nWorkflow {status} in {result.total_duration_ms}ms"
        )

    def _on_workflow_error(self, error: str):
        self._execute_btn.setEnabled(True)
        self._cancel_btn.setEnabled(False)
        self._report_edit.setPlainText(f"Workflow error: {error}")


class AICore(QWidget):
    def __init__(self):
        super().__init__()
        self.angle = 0
        self.pulse = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.animate)
        self.timer.start(30)
        self.setMinimumSize(300, 300)

    def animate(self):
        self.angle = (self.angle + 2) % 360
        self.pulse = (self.pulse + 1) % 100
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = self.rect().center()
        radius = min(self.width(), self.height()) // 4
        p.setPen(QPen(QColor("#0d5770"), 1))
        for r in [radius+35, radius+55, radius+75]:
            p.drawEllipse(c, r, r)

        p.save()
        p.translate(c)
        p.rotate(self.angle)
        p.setPen(QPen(QColor("#33d9ff"), 2))
        for r in [radius+35, radius+55]:
            p.drawArc(-r, -r, 2*r, 2*r, 0, 70*16)
        p.restore()

        glow = 25 + int(8 * abs(math.sin(self.pulse/10)))
        p.setBrush(QBrush(QColor(0, 145, 190, 45)))
        p.setPen(QPen(QColor("#61e8ff"), 2))
        p.drawEllipse(c, radius+glow, radius+glow)
        p.setBrush(QBrush(QColor("#062431")))
        p.drawEllipse(c, radius, radius)

        p.setPen(QPen(QColor("#8ff3ff")))
        font = QFont("Segoe UI", 18, QFont.Bold)
        p.setFont(font)
        p.drawText(self.rect(), Qt.AlignCenter, "NOVA")

        p.setPen(QPen(QColor("#4cdfff")))
        p.setFont(QFont("Segoe UI", 8, QFont.Bold))
        p.drawText(self.rect().adjusted(0, 52, 0, 0), Qt.AlignCenter, "NEURAL CORE")


class NovaWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        make_sound_pack(SOUNDS_DIR)
        started = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.db = MemoryDB(conversation_title=f"NOVA session {started}")
        self.conversation_named = False
        self.client = OpenCodeClient()
        # AI provider / model registry (persistence, auto-detection, free-vs-paid).
        self.model_registry = ModelRegistry()
        # n8n automation + multi-agent system (v3.2.0).
        self.n8n_settings = N8nSettings()
        self.n8n_client = N8nClient(
            base_url=self.n8n_settings.base_url,
            webhook_secret=self.n8n_settings.webhook_secret,
            api_key=self.n8n_settings.api_key,
        )
        self.agent_registry = AgentRegistry()
        self.project_manager = ProjectManager()
        self.multi_agent_workflow = MultiAgentWorkflow(
            open_code_client=self.client,
            agent_registry=self.agent_registry,
            project_manager=self.project_manager,
        )
        self.voice = VoiceEngine()
        self.messages = []
        self.mic_muted = False
        # One persistent OpenCode session per conversation so approval
        # resume (--session continuation) always targets the right session.
        # OpenCode requires session IDs to start with "ses".
        self.opencode_session_id = f"ses_nova-{uuid.uuid4().hex[:12]}"
        # Apply the saved (or auto-selected) model to the client.
        self._apply_selected_model()
        self.current_thread: Optional[QThread] = None
        self.current_worker: Optional[OpenCodeWorker] = None
        self.approval_pending = False
        self._is_generating = False
        self._approval_details: Optional[dict] = None
        self._approval_sid: Optional[str] = None
        self.opencode_logs: list = []
        self.voice_bridge = VoiceBridge()
        self.voice_bridge.heard.connect(self.on_voice_heard)
        self.voice_bridge.mic_error.connect(self.on_voice_error)
        self.setWindowTitle(f"{APP_NAME} AI Assistant v{APP_VERSION}")
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setStyleSheet(STYLE)
        self.build_ui()
        self.update_stats()
        self.update_clock()
        if ALWAYS_LISTEN:
            self.start_continuous_voice()

    def panel(self):
        f = QFrame()
        f.setObjectName("panel")
        return f



    def label(self, text, object_name=None):
        label_widget = QLabel(text)
        if object_name:
            label_widget.setObjectName(object_name)
        return label_widget

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 14, 18, 18)
        root.setSpacing(12)

        header = QHBoxLayout()
        header.addWidget(self.label("N O V A", "title"))
        header.addStretch()
        self.status = self.label("● SYSTEM INITIALIZING", "status")
        header.addWidget(self.status)
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(12)

        # Left system panel
        left = self.panel()
        lv = QVBoxLayout(left)
        lv.addWidget(self.label("SYSTEM TELEMETRY", "section"))
        self.cpu = self.add_meter(lv, "CPU")
        self.ram = self.add_meter(lv, "RAM")
        self.gpu = self.add_meter(lv, "GPU")
        self.disk = self.add_meter(lv, "DISK")
        lv.addSpacing(10)
        self.gpu_info = self.label("GPU TEMP  -- °C")
        lv.addWidget(self.gpu_info)
        self.clock = self.label("--")
        lv.addWidget(self.clock)
        lv.addStretch()

        # Center
        center = self.panel()
        cv = QVBoxLayout(center)
        self.core = AICore()
        cv.addWidget(self.core, 1)
        self.state = self.label("● STANDBY", "status")
        self.state.setAlignment(Qt.AlignCenter)
        cv.addWidget(self.state)
        self.wave = self.label("▁▂▃▄▅▄▃▂▁")
        self.wave.setAlignment(Qt.AlignCenter)
        cv.addWidget(self.wave)

        # Right
        right = self.panel()
        rv = QVBoxLayout(right)
        rv.addWidget(self.label("NEURAL CONSOLE", "section"))
        self.chat = QTextEdit()
        self.chat.setReadOnly(True)
        self.chat.setPlaceholderText("NOVA communication stream...")
        rv.addWidget(self.chat, 1)

        input_row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText("Command NOVA...")
        self.input.returnPressed.connect(self.send_message)
        input_row.addWidget(self.input, 1)
        self.send_btn = QPushButton("SEND")
        self.send_btn.clicked.connect(self.send_message)
        input_row.addWidget(self.send_btn)
        rv.addLayout(input_row)

        btns = QHBoxLayout()
        self.listen_btn = QPushButton("🎙 LISTEN")
        self.listen_btn.setToolTip(
            "NOVA is always listening automatically. Click to mute/unmute the mic."
        )
        self.listen_btn.clicked.connect(self.toggle_mic)
        btns.addWidget(self.listen_btn)

        self.speak_btn = QPushButton("🔊 SPEAK")
        self.speak_btn.setToolTip(
            "Replies are spoken automatically. Click to replay the last answer."
        )
        self.speak_btn.clicked.connect(self.speak_last)
        btns.addWidget(self.speak_btn)

        for text, fn in [
            ("SYSTEM", self.show_system),
            ("MEMORY", self.show_memory),
            ("DATABASE", self.show_database),
            ("LOGS", self.show_logs),
            ("SETTINGS", self.open_settings),
            ("AGENTS", self.open_agents),
            ("PROJECTS", self.open_projects),
            ("MULTI-AGENT", self.open_multi_agent),
            ("AUTOMATION", self.open_automation),
        ]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            btns.addWidget(b)
        rv.addLayout(btns)

        body.addWidget(left, 1)
        body.addWidget(center, 2)
        body.addWidget(right, 3)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        self.footer_label = self.label(
            f"NOVA CORE // {self.client.model or 'not selected'} // "
            f"Agents: 0/0 // DB: {database.ACTIVE_BACKEND.upper()}"
        )
        footer.addWidget(self.footer_label)
        self._refresh_agent_footer()
        footer.addStretch()
        footer.addWidget(self.label("CTRL+SHIFT+SPACE  VOICE"))
        root.addLayout(footer)

        self.hotkey_timer = QTimer(self)
        self.hotkey_timer.timeout.connect(self.check_hotkey)
        self.hotkey_timer.start(200)

    def add_meter(self, layout, name):
        layout.addWidget(self.label(name, "section"))
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setFormat("%p%")
        layout.addWidget(bar)
        return bar

    def update_clock(self):
        self.clock.setText(datetime.now().strftime("%A  %d %B %Y\n%H:%M:%S"))
        QTimer.singleShot(1000, self.update_clock)

    def update_stats(self):
        s = get_stats()
        self.cpu.setValue(int(s["cpu"]))
        self.ram.setValue(int(s["ram"]))
        self.gpu.setValue(int(s["gpu_data"]["gpu"]))
        self.disk.setValue(int(s["disk"]))
        self.gpu_info.setText(
            f"GPU {s['gpu_data']['gpu']:.0f}%  |  "
            f"VRAM {s['gpu_data']['vram_used']:.0f}/{s['gpu_data']['vram_total']:.0f} MB  |  "
            f"{s['gpu_data']['temperature']:.0f}°C"
        )
        oc_part = (
            "OPENCODE NOT INSTALLED" if not self.client.is_installed()
            else "OPENCODE ONLINE" if self.client.is_online()
            else "OPENCODE OFFLINE"
        )
        n8n_result = self.n8n_client.test_connection()
        n8n_part = "N8N ONLINE" if n8n_result["reachable"] else "N8N OFFLINE"
        self.status.setText(f"● {oc_part}  |  {n8n_part}")
        QTimer.singleShot(1500, self.update_stats)

    def set_state(self, text):
        self.state.setText(text)

    def append_chat(self, who, text):
        self.chat.append(f"<b style='color:#54ddff'>{who}</b><br>{text}<br>")

    def send_message(self):
        # While OpenCode is generating, SEND becomes CANCEL.
        if self._is_generating:
            self.cancel_generation()
            return
        # While a restricted operation awaits approval, the user's typed
        # answer (yes/no) resolves it.
        if self.approval_pending:
            self._answer_approval(self.input.text().strip())
            return

        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.append_chat("USER", text)
        self.db.add_message("user", text)
        if not self.conversation_named:
            self.db.rename_conversation(text[:60])
            self.conversation_named = True
        self.messages.append({"role": "user", "content": text})

        self.set_state("◉ THINKING")
        self._set_generating(True)

        recent_memory = self.db.recent_memories()
        if recent_memory:
            context = "\nRelevant memory:\n" + "\n".join("- " + x for x in recent_memory)
            request_messages = self.messages[-10:] + [{"role": "system", "content": context}]
        else:
            request_messages = self.messages[-10:]

        self._run_chat(request_messages, speak=True, tool_depth=0)

    def cancel_generation(self):
        """Cancel an in-flight OpenCode run (stops the subprocess)."""
        self._is_generating = False
        self.send_btn.setText("SEND")
        self.send_btn.setEnabled(False)
        self.set_state("● READY")
        if self.client is not None:
            self.client.cancel()
        self.append_chat("NOVA", "Generation cancelled.")

    def _set_generating(self, generating: bool) -> None:
        self._is_generating = generating
        if generating:
            self.send_btn.setText("CANCEL")
            self.send_btn.setEnabled(True)
        else:
            self.send_btn.setText("SEND")
            self.send_btn.setEnabled(True)

    def _run_chat(self, messages, speak=True, tool_depth=0, session_id=None):
        """Start an asynchronous OpenCode chat on a QThread."""
        sid = session_id or self.opencode_session_id

        def run_fn():
            return self.client.chat(messages, session_id=sid, timeout=OPENCODE_TIMEOUT)

        self._start_worker(run_fn, sid, speak, tool_depth)

    def _start_worker(self, run_fn, sid, speak, tool_depth):
        """Wire and start an OpenCodeWorker on its own QThread."""
        worker = OpenCodeWorker(self.client, run_fn, sid)
        thread = QThread(self)
        worker.moveToThread(thread)

        worker.finished.connect(
            lambda text, result: self._on_chat_finished(text, result, speak, tool_depth)
        )
        worker.error.connect(self._on_chat_error)
        worker.approval_requested.connect(
            lambda details, sid2: self._on_approval_requested(details, sid2, speak, tool_depth)
        )
        worker.log.connect(self._on_worker_log)

        thread.started.connect(worker.run)
        thread.finished.connect(self._on_thread_finished)
        self.current_worker = worker
        self.current_thread = thread
        thread.start()
        self._on_worker_log(f"OpenCode session {sid} running")

    def _on_thread_finished(self):
        self.current_thread = None
        self.current_worker = None

    def _on_worker_log(self, message: str):
        try:
            with open(OPENCODE_LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {message}\n")
        except Exception:
            pass

    def _on_chat_finished(self, text, result, speak, tool_depth):
        self.append_chat("NOVA", text)
        self.db.add_message("assistant", text)
        self.messages.append({"role": "assistant", "content": text})
        triggered_tool = self.handle_tool(text, tool_depth=tool_depth)
        if not triggered_tool:
            self.set_state("● READY")
            self._set_generating(False)
            if speak and AUTO_SPEAK:
                self.voice.speak(self._clean_for_speech(text))
        else:
            self.set_state("◉ WORKING")

    def _on_chat_error(self, error):
        self._set_generating(False)
        self.set_state("⚠ CONNECTION ERROR")
        if self.client.is_rate_limit(error):
            self.append_chat(
                "NOVA ERROR",
                f"{error}\n\n"
                "You've hit a rate limit for the current model. "
                "Open SETTINGS and switch to a different model (or a free "
                "OpenCode model), then try again.",
            )
        else:
            self.append_chat("NOVA ERROR", error)

    def _on_approval_requested(self, details, sid, speak, tool_depth):
        self._set_generating(False)
        self.approval_pending = True
        self._approval_details = details
        self._approval_sid = sid
        self.set_state("⚠ APPROVAL REQUIRED")

        tool = details.get("tool", "?")
        raw = details.get("raw_command", "")
        reason = details.get("reason", "")
        can_proceed = details.get("can_proceed", False)
        msg = (
            f"OpenCode requests permission to run a restricted operation.\n\n"
            f"Tool: {tool}\n"
            f"Command: {raw}\n"
            f"Reason: {reason}\n\n"
            "Type YES to approve, anything else to deny."
        )
        if not can_proceed:
            msg += "\n\nThis operation is hard-disabled and cannot be approved."
        self.append_chat("NOVA", msg)
        self._show_approval_dialog(details, sid, speak, tool_depth, can_proceed)

    def _show_approval_dialog(self, details, sid, speak, tool_depth, can_proceed):
        tool = details.get("tool", "?")
        raw = details.get("raw_command", "")
        if not can_proceed:
            QMessageBox.warning(
                self, "Operation blocked",
                f"OpenCode wanted to run:\n{tool} {raw}\n\n"
                "This operation is disabled by NOVA safety settings and cannot be approved."
            )
            self._resume_after_approval(sid, False, details, speak, tool_depth)
            return
        reply = QMessageBox.question(
            self, "OpenCode - human approval required",
            f"OpenCode requests permission to run a restricted operation:\n\n"
            f"Tool: {tool}\nCommand: {raw}\n\nAllow this operation?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        self._resume_after_approval(sid, reply == QMessageBox.Yes, details, speak, tool_depth)

    def _answer_approval(self, text):
        """Resolve a pending approval from the user's typed answer."""
        answer = text.lower().strip()
        approved = answer in ("y", "yes", "approve", "allow", "ok")
        self.input.clear()
        self.approval_pending = False
        details = self._approval_details or {}
        sid = self._approval_sid or self.opencode_session_id
        self._approval_details = None
        self._approval_sid = None
        self._resume_after_approval(sid, approved, details, speak=True, tool_depth=0)

    def _resume_after_approval(self, sid, approved, details, speak, tool_depth):
        """Continue the OpenCode session after the user's decision."""
        self.approval_pending = False
        self._set_generating(True)
        self.set_state("◉ THINKING" if approved else "● READY")

        def run_fn():
            return self.client.resume_after_approval(
                sid, approved, details, timeout=OPENCODE_TIMEOUT
            )

        self._start_worker(run_fn, sid, speak, tool_depth)

    def _clean_for_speech(self, text):
        """Strip TOOL: control lines and basic markdown so TTS doesn't read
        out raw syntax."""
        cleaned = re.sub(r"^TOOL:.*$", "", text, flags=re.MULTILINE)
        cleaned = re.sub(r"[*_`#]+", "", cleaned)
        return cleaned.strip()

    # Comparisons may legitimately need several searches in a row (one per
    # item being compared) - this caps the chain so a confused model can't
    # loop forever calling tools on its own without ever answering.
    MAX_TOOL_CHAIN_DEPTH = 6

    # If a weaker/local model doesn't follow the exact "TOOL: name | arg"
    # format, it often still produces something close - e.g. no "TOOL:"
    # prefix, or an invented name like OPEN_BROWSER instead of the real
    # open_application. This maps those near-misses back to a real tool
    # instead of silently doing nothing.
    TOOL_ALIASES = {
        "open_browser": "open_application",
        "openbrowser": "open_application",
        "launch_application": "open_application",
        "launch_app": "open_application",
        "launchapp": "open_application",
        "open_app": "open_application",
        "openapp": "open_application",
        "start_application": "open_application",
        "browse": "open_url",
        "go_to": "open_url",
        "navigate": "open_url",
        "navigate_to": "open_url",
        "search": "web_search",
        "search_web": "web_search",
        "google": "web_search",
        "new_doc": "new_document",
        "new_presentation": "new_document",
        "create_document": "new_document",
    }
    KNOWN_TOOLS = {
        "system_info", "list_directory", "open_application", "open_url",
        "screenshot", "remember", "recall", "db_stats", "web_search",
        "new_document",
    }

    def _extract_tool_call(self, text):
        """Returns (tool_name, argument) or (None, None). Tries the exact
        required format first, then falls back to catching near-miss
        formats a weaker model might produce instead."""
        match = re.search(r"TOOL:\s*([a-zA-Z_]+)\s*(?:\|\s*(.*?))?\s*$", text, re.MULTILINE)
        if match:
            name = match.group(1).lower()
            arg = (match.group(2) or "").strip()
            return self.TOOL_ALIASES.get(name, name), arg

        # Fallback: a line that looks like "SOME_NAME | argument" or
        # "SOME_NAME: argument" without the required "TOOL:" prefix. Only
        # matches if the left side is letters/underscores only (to avoid
        # false-triggering on ordinary sentences that happen to contain a
        # "|" or ":") and resolves to a tool we actually recognise.
        for fallback_match in re.finditer(
            r"^([A-Za-z][A-Za-z_]{2,30})\s*[|:]\s*(.+)$", text, re.MULTILINE
        ):
            raw_name = fallback_match.group(1).lower()
            canonical = self.TOOL_ALIASES.get(raw_name, raw_name)
            if canonical in self.KNOWN_TOOLS:
                return canonical, fallback_match.group(2).strip()

        return None, None

    def handle_tool(self, text, tool_depth=0):
        """Runs a TOOL: line if the model emitted one (or something close
        enough to one - see _extract_tool_call). Returns True if a tool was
        triggered (so the caller doesn't also speak the raw line as if it
        were the final answer)."""
        name, arg = self._extract_tool_call(text)
        if not name:
            return False

        if tool_depth >= self.MAX_TOOL_CHAIN_DEPTH:
            msg = (
                "That's taking more tool calls than I'll chain in one go - "
                "here's what I've found so far, ask me to keep digging if "
                "you want more."
            )
            self.append_chat("NOVA", msg)
            if AUTO_SPEAK:
                self.voice.speak(msg)
            return True

        if SAFE_MODE and name in CONFIRM_REQUIRED_TOOLS:
            reason = f"Tool request detected: {name}. SAFE MODE requires manual approval."
            log_blocked_tool(name, arg, self.db, reason)
            self.append_chat("NOVA", reason)
            if AUTO_SPEAK:
                self.voice.speak(reason)
            return True

        self.set_state("◉ SEARCHING" if name == "web_search" else "◉ WORKING")
        result = execute_tool(name, arg, self.db)
        self.db.add_message("tool", f"{name}({arg}) -> {result}")
        self.append_chat("TOOL", result)

        # Feed the tool result back to the model so NOVA gives a real,
        # spoken answer instead of just dumping raw tool output.
        followup = {
            "role": "system",
            "content": (
                f"Tool '{name}' returned:\n{result}\n\n"
                "If you were comparing multiple items and still need to "
                "search for another one, you may output one more TOOL line "
                "now. Otherwise, using everything gathered so far, give the "
                "user a short natural spoken answer (and a clear "
                "recommendation if they asked you to decide)."
            ),
        }
        request_messages = self.messages[-10:] + [followup]
        self._run_chat(request_messages, speak=True, tool_depth=tool_depth + 1)
        return True

    # ------------------------------------------------------------------
    # Voice: always-on listening + manual overrides
    # ------------------------------------------------------------------
    def start_continuous_voice(self):
        """Opens the mic once, for the whole session. No LISTEN click needed
        - just talk, and NOVA answers back automatically."""
        def on_heard(text):
            self.voice_bridge.heard.emit(text)

        def on_error(err):
            self.voice_bridge.mic_error.emit(err)

        try:
            self.voice.start_background_listening(on_heard, on_error)
            self.set_state("● LISTENING (VOICE ON)")
            self.append_chat(
                "NOVA",
                "Voice channel is open — just start talking, no button needed. "
                "Click LISTEN any time to mute the mic.",
            )
        except Exception as e:
            self.append_chat(
                "NOVA",
                f"Continuous voice unavailable ({e}). You can still type, "
                "or click LISTEN for a one-off voice command.",
            )

    def on_voice_heard(self, text):
        """Runs on the UI thread whenever the always-on mic finishes a phrase."""
        if self.mic_muted:
            return
        self.input.setText(text)
        self.send_message()

    def on_voice_error(self, err):
        self.append_chat("NOVA", f"[mic error: {err}]")

    def toggle_mic(self):
        """LISTEN button: manual mute/unmute override for the always-on mic."""
        self.mic_muted = not self.mic_muted
        if self.mic_muted:
            self.voice.mute()
            self.listen_btn.setText("🔇 MUTED")
            self.set_state("○ MIC MUTED")
            self.append_chat("NOVA", "Microphone muted.")
        else:
            self.voice.unmute()
            self.listen_btn.setText("🎙 LISTEN")
            self.set_state("● LISTENING (VOICE ON)")
            self.append_chat("NOVA", "Microphone resumed - I'm listening again.")

    def speak_last(self):
        """SPEAK button: manually replay NOVA's last answer (replies are
        already spoken automatically as they arrive)."""
        if self.messages and self.messages[-1]["role"] == "assistant":
            self.voice.speak(self._clean_for_speech(self.messages[-1]["content"]))

    def show_system(self):
        from tools import system_info
        self.append_chat("SYSTEM", str(system_info()))

    def show_memory(self):
        mem = self.db.memories_detailed(20)
        if not mem:
            self.append_chat("MEMORY", "No saved memories.")
            return
        lines = [
            f"#{m['id']:<4} [{m['memory_type']:<10}] imp {m['importance']:>2}  {m['content']}"
            for m in mem
        ]
        self.append_chat("MEMORY", "<pre>" + "\n".join(lines) + "</pre>")

    def show_database(self):
        s = self.db.stats()
        lines = [
            f"Backend       : {database.ACTIVE_BACKEND}",
            f"{database.BACKEND_MESSAGE}",
            "",
            f"conversations : {s['conversations']}",
            f"messages      : {s['messages']}",
            f"memories      : {s['memories']}",
            f"tasks         : {s['tasks']}",
            f"tool_logs     : {s['tool_logs']}",
            "",
            "Recent tools:",
        ]
        for t in self.db.recent_tool_logs(8):
            lines.append(f"  {t['created_at']}  {t['tool_name']:<18} {t['status']}")
        self.append_chat("DATABASE", "<pre>" + "\n".join(lines) + "</pre>")

    def show_logs(self):
        """Display recent OpenCode execution logs in the chat console."""
        logs = self.client.read_logs(30)
        lines = []
        for r in logs:
            lines.append(
                f"{r['timestamp'][:19]}  {r['status']:<18} {r['model']:<24} "
                f"{r['duration_ms']}ms  approval={r['approval_needed']}"
            )
            if r.get("error"):
                lines.append(f"    ERROR: {r['error'][:200]}")
        for m in self.opencode_logs[-10:]:
            lines.append(m)
        if not lines:
            lines.append("(no execution logs yet)")
        self.append_chat("LOGS", "<pre>" + "\n".join(lines) + "</pre>")

    # ------------------------------------------------------------------
    # AI provider / model settings
    # ------------------------------------------------------------------

    def _apply_selected_model(self):
        """Apply the registry's saved (or auto-selected) model to the client."""
        model = self.model_registry.selected_model
        if model:
            self.client.model = model
        # Auto-detect available models and auto-select a free one when there
        # is no saved preference.  Best-effort: never blocks startup.
        try:
            names = self.client.available_models()
            if names:
                self.model_registry.detect_models(names)
                chosen = self.model_registry.auto_select_free()
                if chosen:
                    self.client.model = chosen
        except Exception:
            # OpenCode not installed or slow - user can open SETTINGS later.
            pass

    def _ensure_models_detected(self):
        """Ensure models have been detected from OpenCode (best-effort)."""
        if self.model_registry.models:
            return
        try:
            names = self.client.available_models()
            if names:
                self.model_registry.detect_models(names)
                if not self.model_registry.selected_model:
                    self.model_registry.auto_select_free()
                    self._apply_selected_model()
        except Exception:
            pass

    def open_settings(self):
        """Open the AI provider & model settings dialog."""
        self._ensure_models_detected()
        dialog = SettingsDialog(self, self.model_registry, self.client)
        if dialog.exec():
            # Selection was saved and applied inside the dialog.
            self._refresh_footer()
            self.append_chat(
                "NOVA",
                f"AI model set to {self.client.model} "
                f"({self.model_registry.selected_provider}).",
            )

    def _refresh_footer(self):
        provider = self.model_registry.selected_provider or "opencode"
        model = self.client.model or "not selected"
        paid = self.model_registry.is_selection_paid()
        tag = " [PAID]" if paid else ""
        proj = self.project_manager.selected_project
        proj_tag = f"Project: {proj.name}" if proj else "Project: none"
        self.footer_label.setText(
            f"NOVA CORE // {provider}/{model}{tag} // "
            f"{proj_tag} // DB: {database.ACTIVE_BACKEND.upper()}"
        )

    # ------------------------------------------------------------------
    # Agent Management
    # ------------------------------------------------------------------

    def open_agents(self):
        """Open the Agent Management dialog."""
        dialog = AgentDialog(self, self.agent_registry, self.model_registry)
        if dialog.exec():
            self._refresh_agent_footer()
            self.append_chat(
                "NOVA",
                "Agent configuration updated. Use AUTOMATION to run a workflow.",
            )

    def show_agents(self):
        """Display agent status summary in the chat console."""
        lines = []
        for agent in self.agent_registry.list_agents():
            enabled_tag = "enabled" if agent.enabled else "disabled"
            paid_tag = ""
            model = self.model_registry.get_model(agent.model)
            if model and not model.is_free:
                paid_tag = " [PAID]"
            lines.append(
                f"{agent.name:<24} {agent.role:<30} "
                f"{agent.provider}/{agent.model}{paid_tag}  "
                f"{agent.status:<22} {enabled_tag}  "
                f"tasks: {agent.tasks_completed}/{agent.tasks_failed}"
            )
        if not lines:
            lines.append("(no agents configured)")
        self.append_chat("AGENTS", "<pre>" + "\n".join(lines) + "</pre>")

    def _refresh_agent_footer(self):
        enabled = len(self.agent_registry.get_enabled_agents())
        total = len(self.agent_registry.list_agents())
        proj = self.project_manager.selected_project
        proj_tag = f"Project: {proj.name}" if proj else "Project: none"
        self.footer_label.setText(
            f"NOVA CORE // {self.client.model or 'not selected'} // "
            f"Agents: {enabled}/{total} // {proj_tag} // "
            f"DB: {database.ACTIVE_BACKEND.upper()}"
        )

    # ------------------------------------------------------------------
    # Project Management
    # ------------------------------------------------------------------

    def open_projects(self):
        """Open the Project Management dialog."""
        dialog = ProjectDialog(self, self.project_manager)
        if dialog.exec():
            self._refresh_agent_footer()
            self.append_chat(
                "NOVA",
                f"Project configuration updated. "
                f"Active: {self.project_manager.selected_project.name if self.project_manager.selected_project else 'none'}",
            )

    def show_projects(self):
        """Display project summary in the chat console."""
        projs = self.project_manager.list_projects()
        lines = []
        selected_id = self.project_manager.selected_project_id
        for p in projs:
            sel = " (selected)" if p.project_id == selected_id else ""
            stack = ""
            if p.stack and p.stack.languages:
                stack = f" [{', '.join(p.stack.languages)}]"
            lines.append(f"{p.name}{sel}{stack}  |  {p.path}")
        if not lines:
            lines.append("(no projects configured)")
        self.append_chat("PROJECTS", "<pre>" + "\n".join(lines) + "</pre>")

    # ------------------------------------------------------------------
    # Multi-Agent Workflow
    # ------------------------------------------------------------------

    def open_multi_agent(self):
        """Open the Multi-Agent Workflow dialog."""
        dialog = MultiAgentWorkflowDialog(
            self,
            self.multi_agent_workflow,
            self.agent_registry,
            self.model_registry,
        )
        dialog.exec()

    # ------------------------------------------------------------------
    # Automation Workflow
    # ------------------------------------------------------------------

    def open_automation(self):
        """Open the Automation Workflow dialog."""
        self._refresh_n8n_status()
        dialog = AutomationDialog(
            self,
            self.n8n_client,
            self.n8n_settings,
            self.agent_registry,
            self.model_registry,
            self.client,
        )
        dialog.exec()

    def _refresh_n8n_status(self):
        result = self.n8n_client.test_connection()
        if result["reachable"]:
            self.status.setText("● N8N ONLINE")
        else:
            self.status.setText("● N8N OFFLINE")

    def check_hotkey(self):
        # Reserved for a future global-hotkey backend.
        pass

    def closeEvent(self, event):
        try:
            self.voice.stop_background_listening()
        except Exception:
            pass
        # Stop any in-flight OpenCode subprocess before exiting.
        self._is_generating = False
        if self.client is not None:
            self.client.cancel()
        self.db.close()
        event.accept()