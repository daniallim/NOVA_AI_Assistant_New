"""
Multi-project management for NOVA v3.2.1.

Allows users to add, remove, select and switch between multiple software
projects.  Each project maintains its own configuration, detected stack
(languages, frameworks, dependencies, Git status) and execution history.
No project name is hardcoded - all projects are user-defined.

Security
--------
* Project configurations are persisted to ``nova_projects.json`` - no
  secrets or authentication tokens.
* Agents are confined to the selected project's directory.
* Project paths are validated to exist and be directories before use.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import config


@dataclass
class ProjectStack:
    """Detected technology stack for a project."""

    languages: List[str] = field(default_factory=list)
    frameworks: List[str] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)
    is_git_repo: bool = False
    git_remote: Optional[str] = None


@dataclass
class Project:
    """A user-defined software project."""

    project_id: str
    name: str
    path: str
    description: str = ""
    stack: Optional[ProjectStack] = None
    created_at: str = ""
    last_accessed: str = ""
    execution_count: int = 0

    def to_dict(self) -> dict:
        data = asdict(self)
        if self.stack is not None:
            data["stack"] = asdict(self.stack)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Project":
        stack_data = data.pop("stack", None)
        stack = ProjectStack(**stack_data) if stack_data else None
        return cls(stack=stack, **data)


# ---------------------------------------------------------------------------
# ProjectManager
# ---------------------------------------------------------------------------

class ProjectManager:
    """Manages multiple software projects with detection and history."""

    def __init__(self, settings_file: Optional[str] = None):
        self.settings_file = settings_file or getattr(
            config, "PROJECTS_FILE", "nova_projects.json"
        )
        self.projects: Dict[str, Project] = {}
        self._selected_project_id: Optional[str] = None
        self._load()

    # ------------------------------------------------------------------
    # Loading / persistence
    # ------------------------------------------------------------------

    def _load(self) -> None:
        """Load projects from disk."""
        try:
            with open(self.settings_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return
        for entry in data.get("projects", []):
            project_id = entry.get("project_id")
            if not project_id:
                continue
            self.projects[project_id] = Project.from_dict(entry)
        self._selected_project_id = data.get("selected_project_id")

    def save(self) -> None:
        """Persist projects to disk (no secrets)."""
        data = {
            "projects": [p.to_dict() for p in self.projects.values()],
            "selected_project_id": self._selected_project_id,
            "updated_at": datetime.now().isoformat(),
        }
        try:
            with open(self.settings_file, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Project CRUD
    # ------------------------------------------------------------------

    def list_projects(self) -> List[Project]:
        return sorted(self.projects.values(), key=lambda p: p.name.lower())

    def get_project(self, project_id: str) -> Optional[Project]:
        return self.projects.get(project_id)

    @property
    def selected_project(self) -> Optional[Project]:
        if self._selected_project_id:
            return self.projects.get(self._selected_project_id)
        return None

    @property
    def selected_project_id(self) -> Optional[str]:
        return self._selected_project_id

    def add_project(
        self,
        name: str,
        path: str,
        description: str = "",
        auto_detect: bool = True,
    ) -> str:
        """Add a project.  Returns the assigned project_id.

        Validates that ``path`` exists and is a directory.
        """
        project_path = Path(path).expanduser().resolve()
        if not project_path.exists() or not project_path.is_dir():
            raise ValueError(f"Not a valid directory: {path}")

        project_id = f"project-{uuid.uuid4().hex[:8]}"
        stack: Optional[ProjectStack] = None
        if auto_detect:
            stack = self._detect_stack(project_path)

        project = Project(
            project_id=project_id,
            name=name,
            path=str(project_path),
            description=description,
            stack=stack,
            created_at=datetime.now().isoformat(),
            last_accessed=datetime.now().isoformat(),
        )
        self.projects[project_id] = project
        self.save()
        return project_id

    def remove_project(self, project_id: str) -> bool:
        """Remove a project.  Returns True if removed."""
        if project_id not in self.projects:
            return False
        del self.projects[project_id]
        if self._selected_project_id == project_id:
            self._selected_project_id = None
        self.save()
        return True

    def select_project(self, project_id: str) -> bool:
        """Select a project as the active one."""
        if project_id not in self.projects:
            return False
        self._selected_project_id = project_id
        project = self.projects[project_id]
        project.last_accessed = datetime.now().isoformat()
        self.save()
        return True

    def deselect_project(self) -> None:
        self._selected_project_id = None
        self.save()

    def update_project(
        self,
        project_id: str,
        updates: dict,
    ) -> bool:
        """Update fields on an existing project."""
        project = self.projects.get(project_id)
        if not project:
            return False
        for key, value in updates.items():
            if hasattr(project, key):
                setattr(project, key, value)
        self.save()
        return True

    def record_execution(self, project_id: str) -> None:
        """Increment execution count for a project."""
        project = self.projects.get(project_id)
        if project:
            project.execution_count += 1
            self.save()

    # ------------------------------------------------------------------
    # Stack detection
    # ------------------------------------------------------------------

    def _detect_stack(self, project_path: Path) -> ProjectStack:
        """Auto-detect languages, frameworks, dependencies and Git status."""
        stack = ProjectStack()

        # Detect languages and frameworks from file patterns.
        detected_languages: List[str] = []
        detected_frameworks: List[str] = []
        detected_deps: List[str] = []

        for lang, patterns in config.PROJECT_DETECTION_PATTERNS.items():
            matched = False
            for pat in patterns:
                if "*" in pat:
                    # Glob pattern (e.g. *.py).
                    if list(project_path.glob(pat)):
                        matched = True
                        break
                else:
                    # Exact filename.
                    if (project_path / pat).exists():
                        matched = True
                        break
            if matched:
                detected_languages.append(lang)
                # Map language to likely frameworks.
                if lang == "Node.js" and (project_path / "package.json").exists():
                    detected_frameworks.append("Node.js")
                if lang == "Python" and (project_path / "requirements.txt").exists():
                    detected_frameworks.append("Python packaging")
                if lang == "Rust" and (project_path / "Cargo.toml").exists():
                    detected_frameworks.append("Cargo")
                if lang == "Go" and (project_path / "go.mod").exists():
                    detected_frameworks.append("Go modules")

        stack.languages = detected_languages
        stack.frameworks = detected_frameworks

        # Detect dependency files content (first lines only, no secrets).
        for dep_file in ("requirements.txt", "package.json", "Cargo.toml", "go.mod"):
            dep_path = project_path / dep_file
            if dep_path.exists():
                try:
                    with open(dep_path, "r", encoding="utf-8") as fh:
                        content = fh.read(2000)
                    detected_deps.append(f"{dep_file}: {len(content.splitlines())} lines")
                except OSError:
                    pass
        stack.dependencies = detected_deps

        # Detect Git repository.
        stack.is_git_repo = any(
            (project_path / indicator).exists()
            for indicator in config.PROJECT_GIT_INDICATORS
        )
        if stack.is_git_repo:
            try:
                result = subprocess.run(
                    ["git", "remote", "get-url", "origin"],
                    cwd=str(project_path),
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if result.returncode == 0 and result.stdout.strip():
                    stack.git_remote = result.stdout.strip()
            except (subprocess.SubprocessError, OSError, FileNotFoundError):
                pass

        return stack

    def redetect_stack(self, project_id: str) -> bool:
        """Re-run stack detection for a project."""
        project = self.projects.get(project_id)
        if not project:
            return False
        project.stack = self._detect_stack(Path(project.path))
        self.save()
        return True

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def is_path_within_project(self, project_id: str, file_path: str) -> bool:
        """Check whether a file path is within the selected project directory.

        Used to enforce that agents cannot access files outside the project.
        """
        project = self.projects.get(project_id)
        if not project:
            return False
        try:
            target = Path(file_path).expanduser().resolve()
            project_root = Path(project.path).expanduser().resolve()
            return str(target).startswith(str(project_root) + os.sep) or (
                target == project_root
            )
        except (OSError, ValueError):
            return False

    def get_selected_project_path(self) -> Optional[str]:
        """Return the selected project's directory path, or None."""
        if self.selected_project:
            return self.selected_project.path
        return None
