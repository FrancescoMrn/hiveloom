"""CI routing must retain checks for code, shipped docs, moves, and unknown paths."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci_changes.py"
spec = importlib.util.spec_from_file_location("ci_changes", SCRIPT)
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


@pytest.mark.parametrize(
    ("paths", "jobs"),
    [
        (["CONTRIBUTING.md", "CHANGELOG.md"], set()),
        (["docs/models.md", "README.md"], {"build"}),
        (["AGENTS.md", "skills/hiveloom-run/SKILL.md"], {"build"}),
        (["src/hiveloom/runner.py"], {"test", "build", "workbench"}),
        (["pyproject.toml"], {"test", "build", "workbench"}),
        (["uv.lock"], {"test", "build", "workbench"}),
        ([".gitignore"], {"test", "build", "workbench"}),
        ([".github/workflows/ci.yml"], {"test", "build", "workbench"}),
        (["scripts/ci_changes.py"], {"test", "build", "workbench"}),
        (["devtools/ui/src/App.tsx"], {"workbench"}),
        (["devtools/ui/package-lock.json"], {"workbench"}),
        (["devtools/ui/server.py"], {"test", "workbench"}),
        (["devtools/ui/copilot/tools/workbench.py"], {"test", "workbench"}),
        (["tests/fixtures/harnesses/quickstart/harness.yaml"], {"test", "build"}),
        (["harnesses/ticket-triage/harness.yaml"], {"test", "build"}),
        (["scripts/package_e2e.py"], {"build"}),
        (["scripts/build_workbench.sh"], {"workbench"}),
        (["docs/spec.md", "devtools/ui/style.css"], {"build", "workbench"}),
        (["new-runtime/entrypoint.py"], {"test", "build", "workbench"}),
    ],
)
def test_job_selection(paths, jobs):
    assert {job for job, enabled in ci.select_jobs(paths).items() if enabled} == jobs


def test_a_move_out_of_runtime_keeps_the_deleted_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.name", "CI Test"], check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], check=True)
    (tmp_path / "src").mkdir()
    original = tmp_path / "src" / "runtime.py"
    original.write_text("# same contents\n")
    subprocess.run(["git", "add", "."], check=True)
    subprocess.run(["git", "commit", "-qm", "base"], check=True)
    original.rename(tmp_path / "CONTRIBUTING.md")
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-qm", "move"], check=True)
    paths = ci.changed_paths("HEAD^", "HEAD")
    assert "src/runtime.py" in paths
    assert all(ci.select_jobs(paths).values())


def test_unavailable_diff_runs_all_checks(monkeypatch, capsys):
    def unavailable(*_args):
        raise subprocess.CalledProcessError(128, ["git", "diff"])

    monkeypatch.setattr(ci, "changed_paths", unavailable)
    monkeypatch.setattr("sys.argv", [str(SCRIPT), "--base", "missing", "--head", "HEAD"])
    ci.main()
    captured = capsys.readouterr()
    assert "running all checks" in captured.err
    assert captured.out.splitlines() == ["test=true", "build=true", "workbench=true"]


def test_manual_full_run_needs_no_diff(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", [str(SCRIPT), "--all"])
    ci.main()
    assert capsys.readouterr().out.splitlines() == ["test=true", "build=true", "workbench=true"]
