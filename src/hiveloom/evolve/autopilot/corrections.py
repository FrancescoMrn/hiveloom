"""Turn a downstream correction into something a future run can be graded on.

When a person fixes one field of an extracted invoice and clicks Save, the
backend holds the right answer. :func:`synthesize_expected` maps that answer
onto the harness's acceptance contract: each corrected top-level scalar field
becomes the expected value of the ``json_field`` criterion that reads it, and a
criterion is added for a field the output schema requires but no criterion
covers yet. Deterministic, no model call.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hiveloom.errors import SpecError
from hiveloom.evolve.research.contract import Check, Contract, Criterion
from hiveloom.spec.io_contract import output_schema

if TYPE_CHECKING:  # pragma: no cover - typing only
    from hiveloom.spec.schema import HarnessSpec

#: ``Contract.criteria`` holds at most this many.
MAX_CRITERIA = 12
#: A longer string is prose. Two good summaries never match word for word, so
#: grading one by equality would make the case impossible to pass.
MAX_EXACT_CHARS = 120

_FIELD_RE = re.compile(r"[A-Za-z_][\w.-]*\Z")


def _comparable(value: Any) -> bool:
    if value is None or isinstance(value, bool | int | float):
        return True
    return isinstance(value, str) and len(value) <= MAX_EXACT_CHARS and "\n" not in value


def _criterion_id(field: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", field.lower()).strip("-")[:36] or "field"
    candidate, suffix = base, 2
    while candidate in taken:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def _as_object(corrected_output: Any) -> dict[str, Any] | None:
    if isinstance(corrected_output, str):
        try:
            corrected_output = json.loads(corrected_output)
        except json.JSONDecodeError:
            return None
    return corrected_output if isinstance(corrected_output, dict) else None


def synthesize_expected(
    spec: HarnessSpec,
    base_dir: str | Path,
    contract: Contract | None,
    corrected_output: Any,
) -> tuple[dict[str, Any], Contract | None]:
    """``(expected, contract)`` for a corrected output.

    ``expected`` is keyed by criterion id, the form the living dataset and the
    scorer use. The returned contract is the one passed in unless a criterion
    had to be added. A plain-text correction only fills existing ``exact``
    criteria: there is no field to compare.
    """
    if corrected_output is None:
        return {}, contract
    criteria = list(contract.criteria) if contract is not None else []
    corrected = _as_object(corrected_output)
    if corrected is None:
        text = str(corrected_output)
        return {c.id: text for c in criteria if c.check.kind == "exact"}, contract

    by_field: dict[str, list[str]] = {}
    for criterion in criteria:
        if criterion.check.kind == "json_field" and criterion.check.field:
            by_field.setdefault(criterion.check.field, []).append(criterion.id)
    try:
        schema = output_schema(spec, base_dir) or {}
    except SpecError:
        schema = {}
    required = {str(name) for name in schema.get("required") or ()}

    expected: dict[str, Any] = {}
    taken = {criterion.id for criterion in criteria}
    added: list[Criterion] = []
    for field, value in corrected.items():
        if not _comparable(value):
            continue
        ids = by_field.get(field)
        if ids is None:
            if (
                field not in required
                or not _FIELD_RE.match(field)
                or len(criteria) + len(added) >= MAX_CRITERIA
            ):
                continue
            new_id = _criterion_id(field, taken)
            taken.add(new_id)
            added.append(
                Criterion(
                    id=new_id,
                    says=f"{field} equals the value confirmed downstream",
                    check=Check(kind="json_field", field=field),
                )
            )
            ids = [new_id]
        expected.update(dict.fromkeys(ids, value))

    if not added:
        return expected, contract
    return expected, Contract(
        criteria=[*criteria, *added],
        goal_thresholds=dict(contract.goal_thresholds) if contract is not None else {},
    )
