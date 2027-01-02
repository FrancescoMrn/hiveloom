"""Module paths published in 1.4 and earlier keep working after a module moves."""

from __future__ import annotations

import ast
import importlib
import subprocess
import sys

import pytest
from fixture_paths import REPO_ROOT

from hiveloom import _compat


@pytest.mark.parametrize("old", sorted(_compat.MOVED))
def test_old_module_path_is_the_new_module(old: str):
    new = importlib.import_module(f"hiveloom.{_compat.MOVED[old]}")

    assert importlib.import_module(f"hiveloom.{old}") is new
    # The alias must not leave its own import record on the real module.
    assert new.__name__ == new.__spec__.name == f"hiveloom.{_compat.MOVED[old]}"


def test_old_paths_work_first_in_a_fresh_interpreter():
    code = (
        "from hiveloom.catalog import ParamSpec\n"
        "from hiveloom import construct, trust\n"
        "import hiveloom.runner\n"
        "import hiveloom.harness.catalog, hiveloom.runtime.safety.trust\n"
        "assert ParamSpec is hiveloom.harness.catalog.ParamSpec\n"
        "assert trust is hiveloom.runtime.safety.trust\n"
        "assert hiveloom.runner.run_harness is hiveloom.run_harness\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("loop.policies", "runtime.loop.policies"),
        ("guardrails.base", "runtime.guardrails.base"),
        ("context.manager", "runtime.context.manager"),
        ("research.service", "evolve.research.service"),
        ("generate.llm", "harness.generate.llm"),
    ],
)
def test_a_module_inside_a_moved_folder_is_not_loaded_twice(old: str, new: str):
    # In a fresh interpreter, old name first: the order that would load a copy.
    code = (
        "import importlib\n"
        f"old = importlib.import_module('hiveloom.{old}')\n"
        f"new = importlib.import_module('hiveloom.{new}')\n"
        f"assert old is new and new.__name__ == 'hiveloom.{new}', (old, new)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_an_unknown_module_is_still_an_import_error():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("hiveloom.no_such_module")


def test_the_workbench_server_imports_what_older_versions_have():
    """It ships on npm and runs on any hiveloom from the launcher's minimum on."""
    tree = ast.parse((REPO_ROOT / "devtools" / "ui" / "server.py").read_text())
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}

    assert not imported & {f"hiveloom.{new}" for new in _compat.MOVED.values()}
    assert not imported & {"hiveloom.harness", "hiveloom.runtime"}
