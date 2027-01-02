"""Select CI jobs from changed paths; uncertainty always runs the full checks."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Iterable

JOBS = ("test", "build", "workbench")


def select_jobs(paths: Iterable[str]) -> dict[str, bool]:
    selected = dict.fromkeys(JOBS, False)
    for path in paths:
        if path.startswith(("src/", ".github/workflows/")) or path in {
            "pyproject.toml", "uv.lock", ".gitignore",
            "scripts/ci_changes.py", "tests/repo/test_ci_changes.py",
        }:
            return dict.fromkeys(JOBS, True)
        if path.startswith("devtools/ui/"):
            selected["workbench"] = True
            if path.endswith(".py"):
                selected["test"] = True  # Python API and copilot tests live in tests/.
        elif path == "scripts/build_workbench.sh":
            selected["workbench"] = True
        elif path == "scripts/package_e2e.py":
            selected["build"] = True
        elif path.startswith(("tests/", "harnesses/")):
            selected["test"] = selected["build"] = True
        elif path.startswith(("docs/", "skills/")) or path in {
            "README.md", "AGENTS.md", "SKILL.md", "LICENSE",
        }:
            selected["build"] = True  # The wheel/sdist carry these guides/assets.
        elif path in {
            "CHANGELOG.md", ".github/CONTRIBUTING.md", ".github/CODE_OF_CONDUCT.md",
            ".github/SECURITY.md",
            ".github/dependabot.yml",
        }:
            continue  # Lint and the planner checks still run.
        else:
            return dict.fromkeys(JOBS, True)  # New/unclassified surfaces need full QA.
    return selected


def changed_paths(base: str, head: str) -> list[str]:
    # No rename detection: moving a runtime file into docs must still test its deletion.
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, head, "--"],
        check=True, capture_output=True,
    )
    return [path.decode("utf-8", errors="surrogateescape")
            for path in result.stdout.split(b"\0") if path]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="Run all checks without a diff")
    parser.add_argument("--base")
    parser.add_argument("--head")
    args = parser.parse_args()
    if args.all:
        selected = dict.fromkeys(JOBS, True)
    elif args.base and args.head:
        try:
            selected = select_jobs(changed_paths(args.base, args.head))
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"Cannot determine changed files; running all checks ({type(exc).__name__})",
                  file=sys.stderr)
            selected = dict.fromkeys(JOBS, True)
    else:
        parser.error("pass --all or both --base and --head")
    for job, enabled in selected.items():
        print(f"{job}={str(enabled).lower()}")


if __name__ == "__main__":
    main()
