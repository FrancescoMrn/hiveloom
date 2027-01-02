"""Snapshots, tiered auto-promotion, and live post-promotion auto-rollback."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hiveloom.errors import SpecError
from hiveloom.evolve import proposals as proposals_mod
from hiveloom.evolve.assess import assess_evolution
from hiveloom.evolve.evolver import read_counter
from hiveloom.evolve.stats import fisher_exact
from hiveloom.logging.hive import Hive
from hiveloom.logging.trace import spec_version_hash
from hiveloom.spec.loader import atomic_write_text, harness_path, load_spec, validate_harness
from hiveloom.spec.schema import HarnessSpec

from .dataset import LivingDataset, autopilot_root

_BEHAVIORAL_DIRS = ("tools", "skills", "playbooks", "schemas", "validators")


def snapshots_dir(harness_dir: str | Path) -> Path:
    return autopilot_root(harness_dir) / "snapshots"


def take_snapshot(harness_dir: str | Path) -> dict[str, Any]:
    """Capture a byte-exact snapshot of the harness's current behavioral files."""
    base = harness_path(harness_dir).parent
    spec = load_spec(base)
    version = spec_version_hash(spec, base)
    snap_root = snapshots_dir(base) / version
    if snap_root.is_dir():
        shutil.rmtree(snap_root)
    files_dir = snap_root / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(base / "harness.yaml", snap_root / "harness.yaml")
    tracked: list[str] = []
    for sub in _BEHAVIORAL_DIRS:
        sub_dir = base / sub
        if not sub_dir.is_dir():
            continue
        for fp in sorted(sub_dir.rglob("*")):
            if fp.is_file() and "__pycache__" not in fp.parts and not fp.name.endswith(".bak"):
                rel = fp.relative_to(base).as_posix()
                dest = files_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fp, dest)
                tracked.append(rel)

    manifest = {
        "version_hash": version,
        "counter": read_counter(base / "harness.yaml"),
        "taken_at": datetime.now(UTC).isoformat(),
        "files": tracked,
    }
    atomic_write_text(snap_root / "manifest.json", json.dumps(manifest, indent=2) + "\n")
    return manifest


def restore_snapshot(harness_dir: str | Path, version_hash: str) -> str:
    """Atomically restore ``harness_dir`` to the saved snapshot ``version_hash``."""
    base = harness_path(harness_dir).parent
    snap_root = snapshots_dir(base) / version_hash
    manifest_path = snap_root / "manifest.json"
    if not manifest_path.is_file() or not (snap_root / "harness.yaml").is_file():
        raise SpecError(f"no saved autopilot snapshot for version '{version_hash}'")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    wanted_files = set(manifest.get("files") or [])
    files_dir = snap_root / "files"

    # Remove behavioral files created after the snapshot, then restore tracked ones.
    for sub in _BEHAVIORAL_DIRS:
        sub_dir = base / sub
        if not sub_dir.is_dir():
            continue
        for fp in sorted(sub_dir.rglob("*")):
            if fp.is_file() and "__pycache__" not in fp.parts:
                rel = fp.relative_to(base).as_posix()
                if rel not in wanted_files:
                    fp.unlink(missing_ok=True)

    for rel in sorted(wanted_files):
        src = files_dir / rel
        dest = base / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)

    yaml_text = (snap_root / "harness.yaml").read_text(encoding="utf-8")
    atomic_write_text(base / "harness.yaml", yaml_text)
    validate_harness(base)
    restored_spec = load_spec(base)
    return spec_version_hash(restored_spec, base)


def _passes_regression_gate(program_state: dict[str, Any]) -> tuple[bool, str]:
    """Check whether the winning candidate improved working cases without holdout regression."""
    if program_state.get("incumbent") in (None, "c0"):
        return False, "no_improvement_kept"
    kept = [e for e in program_state.get("experiments", []) if e.get("kept")]
    if not kept:
        return False, "no_kept_experiments"

    holdout = (program_state.get("split") or {}).get("holdout") or []
    confirmation = program_state.get("confirmation") or {}
    if not holdout:
        return True, "working_confirmed_no_holdout"

    if not confirmation.get("ran"):
        return False, "sealed_confirmation_did_not_run"
    strength = str(confirmation.get("strength") or "")
    if strength == "contradicted":
        return False, "contradicted_on_regression_holdout"

    worsened = confirmation.get("worsened_pairs")
    if isinstance(worsened, int) and worsened > 0:
        return False, f"regression_holdout_worsened_pairs ({worsened})"

    before_rate = confirmation.get("before_rate")
    after_rate = confirmation.get("after_rate")
    if isinstance(before_rate, (int, float)) and isinstance(after_rate, (int, float)):
        if after_rate + 1e-9 < before_rate:
            return False, f"regression_holdout_dropped ({before_rate:.2f} -> {after_rate:.2f})"
    if strength in ("confirmed", "supported"):
        return True, f"holdout_{strength}"
    if (
        isinstance(before_rate, (int, float))
        and isinstance(after_rate, (int, float))
        and after_rate >= before_rate
        and (worsened or 0) == 0
    ):
        return True, "holdout_non_regressing"
    return False, f"holdout_{strength or 'inconclusive'}"


def apply_tiered_promotion(
    harness_dir: str | Path,
    program_name: str,
    program_state: dict[str, Any],
    *,
    hive_path: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate a finished autopilot program's promotion under ``autopilot.mode``."""
    base = harness_path(harness_dir).parent
    spec = load_spec(base)
    mode = spec.evolution.autopilot.mode
    promotion = program_state.get("promotion")
    if not promotion or promotion.get("status") != "pending":
        return {"promoted": False, "action": "none", "reason": "no_pending_promotion"}

    proposal_id = str(promotion["proposal_id"])
    gate_ok, gate_reason = _passes_regression_gate(program_state)
    if not gate_ok:
        return {
            "promoted": False,
            "action": "queued",
            "proposal_id": proposal_id,
            "reason": gate_reason,
        }

    if mode == "manual":
        return {
            "promoted": False,
            "action": "queued_manual_mode",
            "proposal_id": proposal_id,
            "reason": gate_reason,
        }

    with Hive(hive_path) as hive:
        record = proposals_mod.get_proposal(hive, proposal_id)
        if record is None:
            return {"promoted": False, "action": "missing_proposal", "proposal_id": proposal_id}
        if record.gate.code_changes:
            return {
                "promoted": False,
                "action": "queued_unconfined_code",
                "proposal_id": proposal_id,
                "reason": "proposal includes unconfined code changes",
            }
        if mode == "auto_declarative" and record.gate.confined_code_changes:
            return {
                "promoted": False,
                "action": "queued_confined_code_in_declarative_mode",
                "proposal_id": proposal_id,
                "reason": "auto_declarative mode queues Python helper changes for review",
            }

        snap = take_snapshot(base)
        old_hash = snap["version_hash"]
        applied = proposals_mod.apply_proposal_by_id(
            hive,
            base,
            proposal_id,
            approve_code=None,
            approve_confined_code=(lambda _: True) if mode == "auto_confirmed" else None,
            approve_prose=lambda _: True,
        )

    if not applied.changed:
        return {
            "promoted": False,
            "action": "no_change",
            "proposal_id": proposal_id,
            "reason": "apply produced no change",
        }

    # Graduate up to 2 working cases that existed during this cycle to regression protection.
    new_spec = load_spec(base)
    dataset = LivingDataset(base)
    working_ids = list((program_state.get("split") or {}).get("working") or [])
    graduated = dataset.graduate_cases(new_spec, working_ids, max_graduate=2)

    # Compute baseline reference success rate from the program's final working runs
    # so live rollback can detect catastrophic drop even when old_hash had few live runs.
    kept = [e for e in program_state.get("experiments", []) if e.get("kept")]
    raw_after = kept[-1].get("after_rate") if kept else None
    expected_success = float(raw_after) if isinstance(raw_after, (int, float)) else 0.8

    return {
        "promoted": True,
        "action": f"auto_promoted_{mode}",
        "proposal_id": proposal_id,
        "program": program_name,
        "from_version": old_hash,
        "to_version": applied.new_version_hash,
        "counter": applied.counter,
        "holdout_check": gate_reason,
        "graduated_cases": graduated,
        "expected_success_rate": expected_success,
    }


def check_and_maybe_rollback(
    spec: HarnessSpec,
    harness_dir: str | Path,
    autopilot_state: dict[str, Any],
    *,
    hive_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Check live post-promotion runs and auto-revert if significantly regressed."""
    auto = spec.evolution.autopilot
    if not auto.auto_rollback:
        return None
    active = autopilot_state.get("active_promotion")
    if not isinstance(active, dict):
        return None

    base = harness_path(harness_dir).parent
    current_hash = spec_version_hash(spec, base)
    if active.get("to_version") != current_hash:
        return None
    prev_hash = str(active.get("from_version") or "")
    if not prev_hash or not (snapshots_dir(base) / prev_hash / "manifest.json").is_file():
        return None

    window = auto.rollback_window_runs
    with Hive(hive_path) as hive:
        live_new = [
            row
            for row in hive._conn.execute(
                """
                SELECT r.run_id, r.status, o.outcome
                FROM runs r
                LEFT JOIN run_outcomes o ON o.run_id = r.run_id
                WHERE r.harness_key = ?
                  AND r.held_out IS NULL
                  AND r.harness_version_hash = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM eval_cells ec WHERE ec.run_id = r.run_id
                  )
                """,
                (spec.identity, current_hash),
            ).fetchall()
        ]
        if len(live_new) < window:
            return None

        evolutions = [
            row
            for row in hive.evolutions(spec.identity)
            if row["old_version_hash"] == prev_hash and row["new_version_hash"] == current_hash
        ]
        regressed = False
        reason = ""
        evolution_id = evolutions[0]["evolution_id"] if evolutions else None
        if evolutions:
            assessment = assess_evolution(
                hive, spec.identity, evolutions[0], min_runs=window
            )
            if assessment.verdict == "regressed":
                regressed = True
                reason = assessment.summary

        if not regressed:
            # Fallback guard when prev_hash had too few unpaired live runs for
            # assess_evolution: compare live pass rate against the promoted
            # candidate's confirmed benchmark rate (synthetic 10-trial prior).
            passes = sum(
                1
                for r in live_new
                if r["outcome"] != "failure"
                and (r["outcome"] == "success" or r["status"] == "success")
            )
            fails = len(live_new) - passes
            new_rate = passes / len(live_new)
            ref_rate = float(active.get("expected_success_rate", 0.8))
            ref_n = max(window, 10)
            ref_passes = round(ref_rate * ref_n)
            ref_fails = ref_n - ref_passes
            if new_rate + 0.25 < ref_rate and fisher_exact(
                ref_passes, ref_fails, passes, fails
            ) < 0.05:
                regressed = True
                reason = (
                    f"live success rate {new_rate:.0%} ({passes}/{len(live_new)}) "
                    f"regressed significantly vs benchmark {ref_rate:.0%}"
                )

        if not regressed:
            return None

        restored_hash = restore_snapshot(base, prev_hash)
        now = datetime.now(UTC).isoformat()
        hive.record_evolution(
            spec.identity,
            current_hash,
            restored_hash,
            read_counter(base / "harness.yaml"),
            f"autopilot auto-rollback: {reason}",
            now,
            changes={"revert_of": evolution_id, "auto_rollback": True},
        )
        if evolution_id is not None:
            hive.record_evolution_decision(
                evolution_id,
                {
                    "action": "reverted",
                    "verdict": "regressed",
                    "reason": reason,
                    "decided_at": now,
                },
            )
        return {
            "rolled_back": True,
            "from_version": current_hash,
            "to_version": restored_hash,
            "reason": reason,
            "live_runs_evaluated": len(live_new),
        }
