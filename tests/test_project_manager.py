"""
Tests for the multi-project manager (project_manager.py).

Fully unit-tested; no filesystem changes outside temp dirs.
"""

from pathlib import Path

from project_manager import Project, ProjectManager, ProjectStack


def _tmp_projects(tmp_path):
    return str(tmp_path / "nova_projects.json")


def test_add_project(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "myproj"
    proj_dir.mkdir()
    (proj_dir / "main.py").write_text("print('hello')")

    pid = pmgr.add_project("My Project", str(proj_dir), "A test project")
    assert pid and pid.startswith("project-")
    proj = pmgr.get_project(pid)
    assert proj is not None
    assert proj.name == "My Project"
    assert proj.path == str(proj_dir.resolve())
    assert proj.description == "A test project"


def test_add_project_invalid_path(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    try:
        pmgr.add_project("Bad", "/nonexistent/path/xyz")
        assert False, "Should have raised ValueError"
    except ValueError:
        pass


def test_select_and_deselect_project(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    pid = pmgr.add_project("Proj", str(proj_dir))

    assert pmgr.select_project(pid) is True
    assert pmgr.selected_project is not None
    assert pmgr.selected_project.name == "Proj"

    pmgr.deselect_project()
    assert pmgr.selected_project is None


def test_remove_project(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    pid = pmgr.add_project("Proj", str(proj_dir))

    assert pmgr.remove_project(pid) is True
    assert pmgr.get_project(pid) is None
    assert pmgr.selected_project_id is None


def test_remove_project_selects_none_if_removed(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    pid = pmgr.add_project("Proj", str(proj_dir))
    pmgr.select_project(pid)
    assert pmgr.selected_project_id == pid

    pmgr.remove_project(pid)
    assert pmgr.selected_project_id is None


def test_list_projects_sorted(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    for name in ["Zebra", "Alpha", "Middle"]:
        d = tmp_path / name.lower()
        d.mkdir()
        pmgr.add_project(name, str(d))

    names = [p.name for p in pmgr.list_projects()]
    assert names == ["Alpha", "Middle", "Zebra"]


def test_stack_detection_python(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "pyproj"
    proj_dir.mkdir()
    (proj_dir / "requirements.txt").write_text("requests>=2.0\n")
    (proj_dir / "app.py").write_text("print(1)")

    pid = pmgr.add_project("PyProj", str(proj_dir))
    proj = pmgr.get_project(pid)
    assert proj.stack is not None
    assert "Python" in proj.stack.languages


def test_stack_detection_node(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "nodeproj"
    proj_dir.mkdir()
    (proj_dir / "package.json").write_text('{"name":"test"}')
    (proj_dir / "index.js").write_text("console.log(1)")

    pid = pmgr.add_project("NodeProj", str(proj_dir))
    proj = pmgr.get_project(pid)
    assert proj.stack is not None
    assert "Node.js" in proj.stack.languages


def test_git_detection(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "gitproj"
    proj_dir.mkdir()
    (proj_dir / ".git").mkdir()
    (proj_dir / ".gitignore").write_text("*.pyc")

    pid = pmgr.add_project("GitProj", str(proj_dir))
    proj = pmgr.get_project(pid)
    assert proj.stack is not None
    assert proj.stack.is_git_repo is True


def test_is_path_within_project(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    pid = pmgr.add_project("Proj", str(proj_dir))
    pmgr.select_project(pid)

    assert pmgr.is_path_within_project(pid, str(proj_dir / "file.py")) is True
    assert pmgr.is_path_within_project(pid, str(tmp_path / "outside.py")) is False


def test_persistence(tmp_path):
    settings_file = str(tmp_path / "nova_projects.json")
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    pid = pmgr.add_project("Proj", str(proj_dir), "desc")
    pmgr.select_project(pid)

    pmgr2 = ProjectManager(settings_file=settings_file)
    assert pmgr2.selected_project_id == pid
    proj = pmgr2.get_project(pid)
    assert proj is not None
    assert proj.name == "Proj"
    assert proj.description == "desc"


def test_record_execution(tmp_path):
    settings_file = _tmp_projects(tmp_path)
    pmgr = ProjectManager(settings_file=settings_file)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    pid = pmgr.add_project("Proj", str(proj_dir))
    pmgr.select_project(pid)

    pmgr.record_execution(pid)
    pmgr.record_execution(pid)
    proj = pmgr.get_project(pid)
    assert proj.execution_count == 2


def test_project_to_dict_from_dict():
    stack = ProjectStack(
        languages=["Python"],
        frameworks=["Django"],
        dependencies=["requests"],
        is_git_repo=True,
        git_remote="git@example.com/repo.git",
    )
    proj = Project(
        project_id="p1",
        name="Test",
        path="/tmp/test",
        description="d",
        stack=stack,
        created_at="2026-01-01",
        last_accessed="2026-01-02",
        execution_count=3,
    )
    d = proj.to_dict()
    assert d["project_id"] == "p1"
    assert d["stack"]["languages"] == ["Python"]
    assert d["stack"]["is_git_repo"] is True

    proj2 = Project.from_dict(d)
    assert proj2.project_id == "p1"
    assert proj2.stack.languages == ["Python"]
    assert proj2.stack.git_remote == "git@example.com/repo.git"


def test_no_projects_default():
    settings_file = _tmp_projects(Path("/tmp"))
    pmgr = ProjectManager(settings_file=settings_file)
    assert pmgr.list_projects() == []
    assert pmgr.selected_project is None
