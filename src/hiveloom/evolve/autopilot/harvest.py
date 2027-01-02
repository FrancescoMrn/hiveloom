"""Continuous usage harvester: captures redacted cases and tool-replay entries from runs.

Invoked best-effort after live runs (never during ``eval`` or ``research``
runs) and on explicit ``hiveloom outcome <run_id> success|failure`` labels.
Makes zero LLM calls.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from hiveloom.evolve.research.execution import _key as replay_key
from hiveloom.runtime.loop.agent_loop import RunResult
from hiveloom.spec.io_contract import FILES_NOTE
from hiveloom.spec.loader import harness_path, load_spec
from hiveloom.spec.schema import HarnessSpec

from .corrections import synthesize_expected
from .dataset import LivingDataset, autopilot_root, scrub_for_autopilot

log = logging.getLogger(__name__)

#: Maximum unique tool-call recordings retained in `.hiveloom/autopilot/replay.jsonl`.
MAX_REPLAY_ENTRIES = 2000
#: Number of clean passing runs harvested as cold-start regression anchors when
#: a harness starts with an empty regression split.
COLD_START_REGRESSION_ANCHORS = 4
#: Runtime/meta tools excluded from replay recording.
_SKIP_REPLAY_TOOLS = frozenset(
    {
        "read_tool_result",
        "search_tool_result",
        "transform_result",
        "search_tools",
        "switch_playbook",
        "search_memory",
        "propose_memory",
        "notes",
        "hand_back",
    }
)
#:Statuses representing operator cancellation or infrastructure auth outage
#: rather than a behavioral harness failure to optimize against.
_NON_HARVESTABLE_STATUSES = frozenset({"stopped", "handed_back"})


def _is_isolated_experiment_dir(base: Path) -> bool:
    """True when ``base`` sits inside ``.hiveloom/research/`` or ``.hiveloom/forks/``."""
    parts = base.resolve().parts
    for index, part in enumerate(parts[:-1]):
        if part == ".hiveloom" and parts[index + 1] in ("research", "forks"):
            return True
    return False


def _is_non_production_context(context: dict[str, Any] | None) -> bool:
    if not isinstance(context, dict):
        return False
    return bool(
        context.get("eval_run_id")
        or context.get("research")
        or context.get("autopilot_eval")
    )


def _inspect_journal(
    spec: HarnessSpec, trace_path: Path
) -> tuple[bool, list[str], dict[str, dict[str, Any]]]:
    """Scan a run's journal once for recovered friction and tool-replay records."""
    has_friction = False
    friction_tags: list[str] = []
    pending_calls: dict[str, dict[str, Any]] = {}
    recordings: dict[str, dict[str, Any]] = {}

    if not trace_path.is_file():
        return False, [], {}

    for line in trace_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = str(event.get("type") or "")
        payload = event.get("payload") or {}

        if etype == "tool_call":
            name = str(payload.get("name") or "")
            call_id = str(payload.get("id") or "")
            if name and call_id and name not in _SKIP_REPLAY_TOOLS:
                pending_calls[call_id] = payload
        elif etype == "tool_result":
            call_id = str(payload.get("id") or "")
            is_err = bool(payload.get("is_error"))
            if is_err:
                has_friction = True
                friction_tags.append(f"tool_error:{payload.get('name', 'unknown')}")
            call = pending_calls.pop(call_id, None)
            if call is not None:
                name = str(call["name"])
                clean_args = scrub_for_autopilot(spec, call.get("input") or {})
                clean_content = str(scrub_for_autopilot(spec, payload.get("content", "")))
                k = replay_key(name, clean_args if isinstance(clean_args, dict) else {})
                recordings[k] = {
                    "key": k,
                    "name": name,
                    "content": clean_content,
                    "is_error": is_err,
                }
        elif etype == "verification_result" and payload.get("passed") is False:
            has_friction = True
            friction_tags.append(f"verifier_retry:{payload.get('verifier', 'unknown')}")
        elif etype in ("turn_truncated", "step_violation"):
            has_friction = True
            friction_tags.append(etype)

    return has_friction, friction_tags, recordings


def _merge_replay_records(replay_path: Path, new_records: dict[str, dict[str, Any]]) -> int:
    if not new_records:
        return 0
    existing: dict[str, dict[str, Any]] = {}
    if replay_path.is_file():
        for line in replay_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict) and "key" in rec:
                existing[str(rec["key"])] = rec
    for key, rec in new_records.items():
        # Pop and re-insert so recency order puts newest entries at the tail.
        existing.pop(key, None)
        existing[key] = rec
    items = list(existing.values())[-MAX_REPLAY_ENTRIES:]
    replay_path.parent.mkdir(parents=True, exist_ok=True)
    from hiveloom.spec.loader import atomic_write_text

    atomic_write_text(
        replay_path,
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items),
    )
    return len(new_records)


def harvest_run(
    spec: HarnessSpec,
    base_dir: str | Path,
    run_input: str,
    result: RunResult,
    *,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Harvest one completed production run into the living dataset and replay store."""
    base = harness_path(base_dir).parent
    if _is_non_production_context(context) or _is_isolated_experiment_dir(base):
        return {"harvested": False, "reason": "non_production_run"}
    if not run_input.strip():
        return {"harvested": False, "reason": "empty_input"}
    if result.status in _NON_HARVESTABLE_STATUSES:
        return {"harvested": False, "reason": f"status_{result.status}"}
    if getattr(result, "kind", "") == "reply":
        # Cases are graded as results, and plain words never pass as one.
        return {"harvested": False, "reason": "plain_reply"}
    if getattr(result, "missing", None):
        return {"harvested": False, "reason": "missing_input"}
    if result.status == "error" and getattr(result, "failure_kind", "") in (
        "auth",
        "credentials",
        "configuration",
    ):
        return {"harvested": False, "reason": "provider_configuration_error"}

    dataset = LivingDataset(base)
    trace_path = Path(result.trace_path) if result.trace_path else Path()
    has_friction, friction_tags, recordings = _inspect_journal(spec, trace_path)
    replayed = _merge_replay_records(dataset.replay_path, recordings)

    if result.status != "success":
        fk = getattr(result, "failure_kind", "") or result.reason[:80]
        case, action = dataset.add_working_case(
            spec,
            input_text=run_input,
            provenance="harvest_failure",
            source_run_id=result.run_id,
            failure_signature=f"{result.status}:{fk}",
        )
        return {
            "harvested": case is not None,
            "split": "working",
            "action": action,
            "case_id": case.id if case else None,
            "replayed": replayed,
        }

    if has_friction:
        sig = ",".join(dict.fromkeys(friction_tags))[:120]
        case, action = dataset.add_working_case(
            spec,
            input_text=run_input,
            provenance="harvest_friction",
            source_run_id=result.run_id,
            failure_signature=sig,
        )
        return {
            "harvested": case is not None,
            "split": "working",
            "action": action,
            "case_id": case.id if case else None,
            "replayed": replayed,
        }

    # Clean success: seed cold-start regression protection when few anchors exist.
    if len(dataset.regression()) < COLD_START_REGRESSION_ANCHORS:
        case, action = dataset.add_regression_case(
            spec,
            input_text=run_input,
            provenance="graduated",
            source_run_id=result.run_id,
            notes="cold-start clean passing run",
        )
        return {
            "harvested": case is not None,
            "split": "regression",
            "action": action,
            "case_id": case.id if case else None,
            "replayed": replayed,
        }

    return {"harvested": False, "reason": "clean_success_already_anchored", "replayed": replayed}


def maybe_harvest_run(
    spec: HarnessSpec,
    base_dir: str | Path,
    run_input: str,
    result: RunResult,
    *,
    context: dict[str, Any] | None = None,
) -> None:
    """Zero-overhead post-run hook: runs only when autopilot or its folder is active."""
    try:
        base = harness_path(base_dir).parent
        if not spec.evolution.autopilot.enabled and not autopilot_root(base).is_dir():
            return
        harvest_run(spec, base, run_input, result, context=context)
    except Exception as exc:  # noqa: BLE001 - harvesting must never fail a completed run
        log.warning(
            "autopilot harvest failed for harness %s: %s: %s",
            spec.name,
            type(exc).__name__,
            exc,
        )


def _cannot_replay(task_text: str, trace_path: str | None) -> str:
    """Why a run's task text alone cannot reproduce it, or ``""`` when it can."""
    if FILES_NOTE in task_text:
        return "depends_on_uploaded_files"
    if trace_path and Path(trace_path).is_file():
        with Path(trace_path).open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") == "run_started":
                    if (event.get("payload") or {}).get("history_turns"):
                        return "depends_on_conversation"
                    break
    return ""


def _harness_dir_from_trace(trace_path: str | None) -> Path | None:
    """Locate the owning harness directory when a trace sits in `<dir>/.hiveloom/traces/`."""
    if not trace_path:
        return None
    p = Path(trace_path)
    for parent in p.parents:
        if (parent / "harness.yaml").is_file() and not _is_isolated_experiment_dir(parent):
            return parent
    return None


def harvest_outcome(
    hive: Any,
    run_id: str,
    outcome_value: str,
    *,
    detail: str = "",
    harness_dir: str | Path | None = None,
    corrected_output: Any = None,
    case_input: str | None = None,
) -> dict[str, Any]:
    """Update a harness's living dataset when a real-world outcome arrives for ``run_id``.

    ``corrected_output`` is what the answer should have been. It becomes the
    case's ``expected`` values, so later versions are graded against it (see
    :mod:`hiveloom.evolve.autopilot.corrections`). ``case_input`` is the text that
    reproduces the run when its recorded task alone does not, as for a later
    turn of a conversation; ``""`` says nothing can.
    """
    row = hive.get_run(run_id)
    if row is None:
        return {"harvested": False, "reason": "unknown_run"}
    base = (
        harness_path(harness_dir).parent
        if harness_dir is not None
        else _harness_dir_from_trace(row.get("trace_path"))
    )
    if base is None or not (base / "harness.yaml").is_file():
        return {"harvested": False, "reason": "harness_dir_not_found"}

    spec = load_spec(base)
    if not spec.evolution.autopilot.enabled and not autopilot_root(base).is_dir():
        return {"harvested": False, "reason": "autopilot_inactive"}

    if row.get("held_out") and corrected_output is None:
        # Nothing to grade against: the run gave no result, and nobody said
        # what the result should have been.
        return {"harvested": False, "reason": row["held_out"]}

    task_text = str(row.get("task") or "").strip()
    if case_input is None:
        reason = _cannot_replay(task_text, row.get("trace_path"))
    else:
        task_text = case_input.strip()
        reason = "" if task_text else "depends_on_uploaded_files"
    if reason:
        return {"harvested": False, "reason": reason}
    if not task_text:
        return {"harvested": False, "reason": "empty_task"}

    dataset = LivingDataset(base)
    current = dataset.load_contract()
    expected, contract = synthesize_expected(spec, base, current, corrected_output)
    if contract is not None and contract is not current:
        dataset.save_contract(contract)
    if outcome_value == "failure":
        case, action = dataset.add_working_case(
            spec,
            input_text=task_text,
            provenance="outcome_failure",
            source_run_id=run_id,
            failure_signature=f"outcome:failure:{detail[:80]}",
            notes=detail,
            expected=expected,
        )
        return {
            "harvested": case is not None,
            "split": "working",
            "action": action,
            "case_id": case.id if case else None,
            "expected_fields": sorted(expected),
        }

    if outcome_value == "success":
        case, action = dataset.add_regression_case(
            spec,
            input_text=task_text,
            provenance="outcome_success",
            source_run_id=run_id,
            notes=detail,
            expected=expected,
            remove_from_working=True,
        )
        return {
            "harvested": case is not None,
            "split": "regression",
            "action": action,
            "case_id": case.id if case else None,
            "expected_fields": sorted(expected),
        }

    return {"harvested": False, "reason": "unsupported_outcome"}
