"""Module paths from hiveloom 1.4 and earlier, still importable.

Harness folders and extension packs in the wild import these names. Each old
path resolves to the *same module object* as the new one, so a class, a cache
or a patched attribute is never duplicated. Add a line here when a module
moves; never remove one outside a major release.
"""

from __future__ import annotations

import importlib
import sys
from importlib.machinery import ModuleSpec
from types import ModuleType

MOVED = {
    "catalog": "harness.catalog",
    "confine": "runtime.safety.confine",
    "construct": "harness.construct",
    "context": "runtime.context",
    "egress": "runtime.safety.egress",
    "eval_reports": "evals.reports",
    "eval_runner": "evals.runner",
    "events": "runtime.events",
    "execution": "runtime.execution",
    "fork": "runtime.fork",
    "generate": "harness.generate",
    "guardrails": "runtime.guardrails",
    "hooks": "runtime.hooks",
    "json_path": "spec.json_path",
    "loop": "runtime.loop",
    "metrics": "logging.metrics",
    "package": "harness.package",
    "playbooks": "runtime.playbooks",
    "private": "runtime.safety.private",
    "research": "evolve.research",
    "runner": "runtime.runner",
    "skills": "runtime.skills",
    "trust": "runtime.safety.trust",
}


class _MovedModules:
    """Import finder and loader for the old names and everything under them."""

    @staticmethod
    def find_spec(fullname: str, path: object = None, target: object = None) -> ModuleSpec | None:
        if not fullname.startswith("hiveloom."):
            return None
        name, dot, below = fullname.removeprefix("hiveloom.").partition(".")
        if name not in MOVED:
            return None
        return ModuleSpec(fullname, _MovedModules, origin=f"hiveloom.{MOVED[name]}{dot}{below}")

    @staticmethod
    def create_module(spec: ModuleSpec) -> ModuleType:
        module = importlib.import_module(str(spec.origin))
        # The import system stamps the alias's spec on whatever is returned
        # here; exec_module puts the module's own one back.
        spec.loader_state = module.__spec__
        return module

    @staticmethod
    def exec_module(module: ModuleType) -> None:
        alias = module.__spec__
        if alias is not None and alias.loader is _MovedModules:
            module.__spec__ = alias.loader_state


def install() -> None:
    # First in line: the regular finder would look up `hiveloom.loop.policies`
    # in the moved package's folder and load a second copy of it.
    if _MovedModules not in sys.meta_path:
        sys.meta_path.insert(0, _MovedModules)
