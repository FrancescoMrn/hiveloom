"""Autopilot state, milestone evaluation, detached background worker, and CLI service."""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hiveloom.errors import HiveloomError, SpecError
from hiveloom.evolve.evolver import read_counter
from hiveloom.evolve.research.engine import Engine
from hiveloom.evolve.research.ledger import Ledger, exclusive
from hiveloom.logging.hive import Hive
from hiveloom.logging.trace import spec_version_hash
from hiveloom.runtime.safety import trust
from hiveloom.spec.loader import atomic_write_text, harness_path, load_spec
from hiveloom.spec.schema import HarnessSpec

from .compare import compare_versions
from .dataset import LivingDataset, autopilot_root
from .eval_bridge import init_autopilot_program
from .promote import (
    apply_tiered_promotion,
    check_and_maybe_rollback,
    restore_snapshot,
    snapshots_dir,
)

log = logging.getLogger(__name__)


class AutopilotBusy(HiveloomError):
    """Another autopilot worker is already optimizing this harness."""


def _state_path(base: Path) -> Path:
    return autopilot_root(base) / "state.json"


def _lock_path(base: Path) -> Path:
    return autopilot_root(base) / "worker.lock"


def _ledger(base: Path) -> Ledger:
    return Ledger(autopilot_root(base) / "ledger.jsonl")


def load_autopilot_state(harness_dir: str | Path) -> dict[str, Any]:
    base = harness_path(harness_dir).parent
    path = _state_path(base)
    if not path.is_file():
        return {
            "paused": False,
            "spent_usd": 0.0,
            "cycles": 0,
            "last_cycle_at": None,
            "last_program": None,
            "last_outcome": None,
            "active_promotion": None,
            "rollbacks": 0,
        }
    return json.loads(path.read_text(encoding="utf-8"))


def save_autopilot_state(harness_dir: str | Path, state: dict[str, Any]) -> None:
    base = harness_path(harness_dir).parent
    path = _state_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = datetime.now(UTC).isoformat()
    atomic_write_text(path, json.dumps(state, indent=2, sort_keys=True) + "\n")


@contextmanager
def _worker_lock(base: Path):
    lock_file = _lock_path(base)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open("a+") as handle, exclusive(handle, blocking=False) as held:
        if not held:
            raise AutopilotBusy(f"an autopilot cycle is already running for {base}")
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"pid": os.getpid(), "started_at": datetime.now(UTC).isoformat()}))
        handle.flush()
        try:
            yield
        finally:
            handle.seek(0)
            handle.truncate()
            handle.flush()


def is_worker_running(harness_dir: str | Path) -> bool:
    base = harness_path(harness_dir).parent
    lock_file = _lock_path(base)
    if not lock_file.exists():
        return False
    with lock_file.open("a+") as handle, exclusive(handle, blocking=False) as held:
        return not held


@contextmanager
def _scoped_hive_env(hive_path: str | Path | None):
    """Ensure research Engine's ``Hive()`` calls hit ``hive_path`` when overridden."""
    if hive_path is None:
        yield
        return
    prev = os.environ.get("HIVELOOM_DB")
    os.environ["HIVELOOM_DB"] = str(Path(hive_path).resolve())
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("HIVELOOM_DB", None)
        else:
            os.environ["HIVELOOM_DB"] = prev


def _live_counts_since(
    hive: Hive,
    harness_key: str,
    version: str,
    since: str | None,
) -> tuple[int, int, int]:
    """Return ``(live_runs, failed_runs, friction_events)`` for ``version`` since ``since``."""
    params: list[Any] = [harness_key, version]
    since_clause = ""
    if since:
        since_clause = " AND COALESCE(r.finished_at, r.started_at) >= ?"
        params.append(since)

    rows = hive._conn.execute(
        f"""
        SELECT r.run_id, r.status, o.outcome
        FROM runs r
        LEFT JOIN run_outcomes o ON o.run_id = r.run_id
        WHERE r.harness_key = ?
          AND r.held_out IS NULL
          AND r.harness_version_hash = ?
          {since_clause}
          AND NOT EXISTS (SELECT 1 FROM eval_cells ec WHERE ec.run_id = r.run_id)
        """,
        tuple(params),
    ).fetchall()
    live_runs = len(rows)
    failed_runs = sum(
        1
        for row in rows
        if row["outcome"] == "failure"
        or (row["outcome"] is None and row["status"] != "success")
    )
    friction = hive.friction_summary(harness_key, since=since, version=version)["events"]
    return live_runs, failed_runs, int(friction)


def should_trigger_autopilot(
    spec: HarnessSpec,
    harness_dir: str | Path,
    *,
    hive_path: str | Path | None = None,
) -> tuple[bool, str]:
    """Decide whether usage milestones qualify a background optimization cycle."""
    auto = spec.evolution.autopilot
    if not auto.enabled:
        return False, "autopilot_disabled"

    base = harness_path(harness_dir).parent
    state = load_autopilot_state(base)
    if state.get("paused"):
        return False, "autopilot_paused"
    if is_worker_running(base):
        return False, "worker_already_running"

    spent = float(state.get("spent_usd") or 0.0)
    if spent >= auto.max_total_usd:
        return False, f"budget_exhausted ({spent:.4f} >= {auto.max_total_usd:.4f})"

    since = state.get("last_cycle_at")
    if since:
        elapsed_min = (
            datetime.now(UTC) - datetime.fromisoformat(str(since))
        ).total_seconds() / 60.0
        if elapsed_min < auto.cooldown_minutes:
            return False, f"cooldown_active ({elapsed_min:.1f}m < {auto.cooldown_minutes:.1f}m)"

    dataset = LivingDataset(base)
    if len(dataset.working()) < 2:
        return False, "insufficient_working_cases"

    version = spec_version_hash(spec, base)
    with Hive(hive_path) as hive:
        runs_n, fails_n, friction_n = _live_counts_since(
            hive, spec.identity, version, since
        )

    if fails_n >= auto.min_failures:
        return True, f"failures_threshold ({fails_n} >= {auto.min_failures})"
    if friction_n >= auto.min_friction_events:
        return True, f"friction_threshold ({friction_n} >= {auto.min_friction_events})"
    if runs_n >= auto.min_runs and (fails_n > 0 or friction_n > 0):
        return True, f"runs_milestone ({runs_n} >= {auto.min_runs})"
    return False, "below_thresholds"


def run_autopilot_cycle(
    harness_dir: str | Path,
    *,
    hive_path: str | Path | None = None,
    director_provider: Any = None,
    executor_provider: Any = None,
    model_probe: Any = None,
    director_model: str | None = None,
    budget_usd: float | None = None,
    rounds: int | None = None,
) -> dict[str, Any]:
    """Execute one complete optimization + tiered-promotion cycle under the worker lock."""
    base = harness_path(harness_dir).parent
    trust.ensure_trusted(base, lambda _p: True)
    with _worker_lock(base), _scoped_hive_env(hive_path):
        spec = load_spec(base)
        auto = spec.evolution.autopilot
        state = load_autopilot_state(base)
        spent_total = float(state.get("spent_usd") or 0.0)
        remaining_total = max(0.0, auto.max_total_usd - spent_total)
        if remaining_total <= 1e-6:
            raise SpecError(
                f"autopilot cumulative budget exhausted "
                f"(${spent_total:.4f} / ${auto.max_total_usd:.4f})"
            )

        cycle_budget = min(float(budget_usd or auto.max_usd_per_cycle), remaining_total)
        cycle_rounds = int(rounds or auto.rounds_per_cycle)
        cycle_num = int(state.get("cycles") or 0) + 1
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        program_name = f"auto-{cycle_num}-{stamp}"

        program = init_autopilot_program(
            base,
            program_name,
            budget_usd=cycle_budget,
            rounds=cycle_rounds,
            director_model=director_model,
            hive_path=hive_path,
        )
        probe = model_probe
        if probe is None and executor_provider is not None:
            from hiveloom.models.capabilities import probe_model

            probe = probe_model(
                spec.model.provider,
                spec.model.id,
                provider=executor_provider,
                live=False,
            )

        engine = Engine(
            program,
            director_provider=director_provider,
            executor_provider=executor_provider,
            model_probe=probe,
        )
        engine.run(until="done")

        prog_state = program.load_state()
        cycle_spent = sum(p.spent for p in program.budget.pools().values())
        try:
            comparison = compare_versions(program.key(), prog_state, hive_path=hive_path)
        except Exception:  # noqa: BLE001 - the cycle is paid for: report it anyway
            log.exception("comparing the versions of %s failed", program_name)
            comparison = None
        promotion_outcome = apply_tiered_promotion(
            base,
            program_name,
            prog_state,
            hive_path=hive_path,
        )

        now = datetime.now(UTC).isoformat()
        state["cycles"] = cycle_num
        state["spent_usd"] = round(spent_total + cycle_spent, 6)
        state["last_cycle_at"] = now
        state["last_program"] = program_name
        state["last_outcome"] = {
            "stop_reason": prog_state.get("stop_reason"),
            "spent_usd": round(cycle_spent, 6),
            "promotion": promotion_outcome,
        }
        if promotion_outcome.get("promoted"):
            state["active_promotion"] = {
                "program": program_name,
                "proposal_id": promotion_outcome["proposal_id"],
                "from_version": promotion_outcome["from_version"],
                "to_version": promotion_outcome["to_version"],
                "expected_success_rate": promotion_outcome.get("expected_success_rate", 0.8),
                "promoted_at": now,
            }
        save_autopilot_state(base, state)
        _ledger(base).append(
            "cycle_finished",
            cycle=cycle_num,
            program=program_name,
            spent_usd=round(cycle_spent, 6),
            promotion=promotion_outcome,
        )
        return {
            "ok": True,
            "cycle": cycle_num,
            "program": program_name,
            "spent_usd": round(cycle_spent, 6),
            "stop_reason": prog_state.get("stop_reason"),
            "promotion": promotion_outcome,
            "comparison": comparison,
            "report": str(program.root / "report.md"),
        }


def spawn_autopilot_worker(
    harness_dir: str | Path,
    *,
    hive_path: str | Path | None = None,
) -> dict[str, Any]:
    """Launch ``hiveloom.evolve.autopilot.worker`` detached so ``run_harness`` never blocks."""
    base = harness_path(harness_dir).parent.resolve()
    log_path = autopilot_root(base) / "worker.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if hive_path is not None:
        env["HIVELOOM_DB"] = str(Path(hive_path).resolve())
    with log_path.open("a", encoding="utf-8") as log_handle:
        proc = subprocess.Popen(  # noqa: S603 - fixed sys.executable invocation
            [sys.executable, "-m", "hiveloom.evolve.autopilot.worker", "--dir", str(base)],
            cwd=str(base),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=log_handle,
            env=env,
            start_new_session=True,
        )
    return {"spawned": True, "pid": proc.pid, "log": str(log_path)}


def maybe_autopilot_tick(
    spec: HarnessSpec,
    harness_dir: str | Path,
    *,
    hive_path: str | Path | None = None,
    context: dict[str, Any] | None = None,
    spawn_fn=None,
) -> dict[str, Any] | None:
    """Post-run non-blocking tick: live auto-rollback check, then milestone spawn."""
    try:
        if not spec.evolution.autopilot.enabled:
            return None
        if isinstance(context, dict) and (
            context.get("eval_run_id")
            or context.get("research")
            or context.get("autopilot_eval")
        ):
            return None
        base = harness_path(harness_dir).parent
        state = load_autopilot_state(base)

        rollback = check_and_maybe_rollback(
            spec, base, state, hive_path=hive_path
        )
        if rollback is not None:
            state["active_promotion"] = None
            state["rollbacks"] = int(state.get("rollbacks") or 0) + 1
            state["last_rollback"] = rollback
            save_autopilot_state(base, state)
            _ledger(base).append("auto_rolled_back", **rollback)
            return rollback

        fire, reason = should_trigger_autopilot(spec, base, hive_path=hive_path)
        if not fire:
            return None
        _ledger(base).append("worker_triggered", reason=reason)
        actual_spawn = spawn_fn or spawn_autopilot_worker
        return actual_spawn(base, hive_path=hive_path)
    except Exception as exc:  # noqa: BLE001 - autopilot tick must never fail a run
        log.warning(
            "autopilot tick failed for harness %s: %s: %s",
            spec.name,
            type(exc).__name__,
            exc,
        )
        return None


def pause_autopilot(harness_dir: str | Path, *, paused: bool) -> dict[str, Any]:
    base = harness_path(harness_dir).parent
    state = load_autopilot_state(base)
    state["paused"] = paused
    save_autopilot_state(base, state)
    _ledger(base).append("paused" if paused else "resumed")
    return {"ok": True, "paused": paused}


def manual_rollback(
    harness_dir: str | Path,
    *,
    to_version: str | None = None,
    hive_path: str | Path | None = None,
) -> dict[str, Any]:
    """Manually roll back to ``to_version`` (or the active promotion's pre-promotion hash)."""
    base = harness_path(harness_dir).parent
    spec = load_spec(base)
    current_hash = spec_version_hash(spec, base)
    state = load_autopilot_state(base)
    target = to_version
    if not target:
        active = state.get("active_promotion") or {}
        target = active.get("from_version")
    if not target:
        snaps = sorted(
            p.name
            for p in snapshots_dir(base).iterdir()
            if p.is_dir() and (p / "manifest.json").is_file() and p.name != current_hash
        ) if snapshots_dir(base).is_dir() else []
        target = snaps[-1] if snaps else None
    if not target:
        raise SpecError("no saved pre-promotion snapshot available to roll back to")

    restored_hash = restore_snapshot(base, target)
    now = datetime.now(UTC).isoformat()
    with Hive(hive_path) as hive:
        hive.record_evolution(
            spec.identity,
            current_hash,
            restored_hash,
            read_counter(base / "harness.yaml"),
            f"manual autopilot rollback to {restored_hash}",
            now,
            changes={"manual_rollback": True},
        )
    state["active_promotion"] = None
    state["rollbacks"] = int(state.get("rollbacks") or 0) + 1
    save_autopilot_state(base, state)
    _ledger(base).append(
        "manual_rollback", from_version=current_hash, to_version=restored_hash
    )
    return {
        "ok": True,
        "from_version": current_hash,
        "to_version": restored_hash,
    }


def autopilot_status(
    harness_dir: str | Path,
    *,
    hive_path: str | Path | None = None,
) -> dict[str, Any]:
    base = harness_path(harness_dir).parent
    spec = load_spec(base)
    auto = spec.evolution.autopilot
    state = load_autopilot_state(base)
    dataset = LivingDataset(base)
    snaps = (
        sorted(p.name for p in snapshots_dir(base).iterdir() if p.is_dir())
        if snapshots_dir(base).is_dir()
        else []
    )
    ready, trigger_reason = should_trigger_autopilot(spec, base, hive_path=hive_path)
    ledger_file = autopilot_root(base) / "ledger.jsonl"
    events = _ledger(base).events()[-20:] if ledger_file.is_file() else []
    return {
        "ok": True,
        "harness": spec.name,
        "version_hash": spec_version_hash(spec, base),
        "config": auto.model_dump(mode="json"),
        "running": is_worker_running(base),
        "paused": bool(state.get("paused")),
        "trigger_ready": ready,
        "trigger_status": trigger_reason,
        "spent_usd": float(state.get("spent_usd") or 0.0),
        "budget_remaining_usd": round(
            max(0.0, auto.max_total_usd - float(state.get("spent_usd") or 0.0)), 6
        ),
        "cycles": int(state.get("cycles") or 0),
        "rollbacks": int(state.get("rollbacks") or 0),
        "last_cycle_at": state.get("last_cycle_at"),
        "last_program": state.get("last_program"),
        "last_outcome": state.get("last_outcome"),
        "active_promotion": state.get("active_promotion"),
        "dataset": dataset.summary(),
        "snapshots": snaps,
        "ledger_tail": [
            {"seq": e["seq"], "ts": e["ts"], "kind": e["kind"], "data": e["data"]}
            for e in events
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hiveloom-autopilot-worker")
    parser.add_argument("--dir", required=True)
    args = parser.parse_args(argv)
    try:
        run_autopilot_cycle(args.dir)
    except AutopilotBusy:
        return 0
    except Exception as exc:  # noqa: BLE001 - logged to worker.log
        sys.stderr.write(f"autopilot worker failed: {type(exc).__name__}: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
