"""Where test fixtures live, so a test file can move without counting parents."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures"
HARNESSES = FIXTURES / "harnesses"
