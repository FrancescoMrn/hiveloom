"""What a cycle's new version does better than the one it started from.

The numbers a person needs to accept or reject it: how many sealed and how many
open cases each version gets right, one open case the new version fixes, and
the claims behind the changes that were kept. Of the sealed cases only the
counts leave, never an id or a word of their content.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from hiveloom.evals.runner import case_key_for
from hiveloom.logging.hive import Hive

#: Longest answer quoted for the fixed case.
MAX_ANSWER_CHARS = 4_000


def _verdicts(hive: Hive, key: str, old: str, new: str) -> dict[str, dict[str, Any]]:
    """Per case both versions ran: whether each got it right, and one run of each.

    A case is right when more than half of its repetitions are.
    """
    failed = {
        run["run_id"]: run["failed"]
        for version in (old, new)
        for run in hive.feature_population(key, version=version)
    }
    cases: dict[str, dict[str, list[str]]] = {}
    for pair in hive.eval_pairs(key, old, new):
        sides = cases.setdefault(pair["case_key"], {"before": [], "after": []})
        sides["before"].append(pair["left"]["run_id"])
        sides["after"].append(pair["right"]["run_id"])
    verdicts = {}
    for case_key, sides in cases.items():
        entry: dict[str, Any] = {}
        for side, runs in sides.items():
            right = [run for run in runs if failed.get(run) is False]
            entry[side] = len(right) * 2 > len(runs)
            entry[f"{side}_run"] = next(
                (run for run in runs if (run in right) == entry[side]), runs[0]
            )
        verdicts[case_key] = entry
    return verdicts


def _count(verdicts: dict[str, dict[str, Any]], case_ids: Iterable[str]) -> dict[str, int]:
    found = [verdicts[k] for k in map(case_key_for, case_ids) if k in verdicts]
    return {
        "cases": len(found),
        "before": sum(entry["before"] for entry in found),
        "after": sum(entry["after"] for entry in found),
        "worse": sum(entry["before"] and not entry["after"] for entry in found),
    }


def _claims(state: dict[str, Any]) -> list[str]:
    """What the kept changes set out to do, in the order they were stacked."""
    hypotheses = {entry["id"]: entry.get("claim") for entry in state.get("hypotheses", [])}
    claims: list[str] = []
    current = state.get("incumbent")
    while current and current != "c0":
        candidate = state["candidates"][current]
        claim = hypotheses.get(candidate.get("hypothesis"))
        if claim and claim not in claims:
            claims.append(str(claim))
        current = candidate.get("parent")
    return list(reversed(claims))


def compare_versions(
    key: str, state: dict[str, Any], *, hive_path: Any = None
) -> dict[str, Any] | None:
    """The comparison of a finished program, or ``None`` when it kept nothing."""
    incumbent = state.get("incumbent")
    if incumbent in (None, "c0"):
        return None
    split = state.get("split") or {}
    working = list(split.get("working") or [])
    old = state["candidates"]["c0"]["version"]
    new = state["candidates"][incumbent]["version"]
    with Hive(hive_path) as hive:
        verdicts = _verdicts(hive, key, old, new)
        fixed = None
        for case_id in working:
            entry = verdicts.get(case_key_for(case_id))
            if entry is None or entry["before"] or not entry["after"]:
                continue
            answers = {}
            for side in ("before", "after"):
                run = hive.get_run(entry[f"{side}_run"]) or {}
                answers[side] = str(run.get("output") or "")[:MAX_ANSWER_CHARS]
            fixed = {"case_id": case_id, **answers}
            break
    return {
        "sealed": _count(verdicts, split.get("holdout") or []),
        "open": _count(verdicts, working),
        "fixed_case": fixed,
        "changes": _claims(state),
    }
