"""The three facts must be true of the log, not only well formed.

It reads the same `data/service.log` the shell tool reads. Feedback says which
fact is wrong and how to establish it, never what the answer is.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

_LOG = Path(__file__).resolve().parents[1] / "data" / "service.log"


def validate(run_output: str, run_context: dict[str, Any]) -> dict[str, Any]:
    try:
        report = json.loads(run_output)
    except (json.JSONDecodeError, TypeError):
        report = None
    if not isinstance(report, dict):
        return {"passed": False, "feedback": "Emit the JSON object alone."}

    lines = _LOG.read_text(encoding="utf-8").splitlines()
    errors = [line for line in lines if " ERROR " in line]
    codes = Counter(match[1] for line in errors if (match := re.search(r"code=(\S+)", line)))
    digest = re.search(r"digest=(\S+)", lines[-1])

    problems = []
    if report.get("dominant_failure_code") != codes.most_common(1)[0][0]:
        problems.append("dominant_failure_code: search for each code= value and compare the counts")
    if report.get("error_count") != len(errors):
        problems.append(
            "error_count: count ERROR lines only; the search ignores case, so it also finds "
            "`errors=` on the SUMMARY line"
        )
    if digest is None or report.get("build_digest") != digest[1]:
        problems.append("build_digest: read the digest= value on the last line of the log")
    return {"passed": not problems, "feedback": "Wrong: " + "; ".join(problems) if problems else ""}
