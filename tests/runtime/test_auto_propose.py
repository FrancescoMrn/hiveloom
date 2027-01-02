"""Direct unit tests for runner._maybe_auto_propose's threshold/cooldown guards.

Exercises the guard chain against a hand-seeded Hive rather than driving full
end-to-end runs per permutation. Timestamps are fully controlled (never real
elapsed wall-clock time) so these tests are deterministic regardless of how
fast they execute.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Reuse the harness-builder helper from the run-integration tests (tests dir
# is on sys.path), mirroring the existing cross-file test-helper precedent
# (e.g. test_evolve.py importing _write_trace from test_hive.py).
from test_run_integration import _auto_harness

from hiveloom.evolve.proposals import create_proposal
from hiveloom.harness import construct
from hiveloom.harness.generate.llm import FakeStrongModel
from hiveloom.logging.hive import Hive
from hiveloom.logging.trace import spec_version_hash
from hiveloom.runtime.loop.agent_loop import RunResult
from hiveloom.runtime.runner import _maybe_auto_propose
from hiveloom.spec.loader import load_spec

_NEW_ISSUE = "brand new different issue"  # a signature the seeded proposal has not seen

_PAYLOAD = json.dumps(
    {
        "rationale": "seed",
        "target": {"signal": "success_rate", "expect": "increase"},
        "yaml_changes": [{"path": "loop.max_turns", "value": 10}],
    }
)


def _harness(tmp_path: Path, *, min_failures: int = 1, cooldown_hours: float = 24.0) -> Path:
    return _auto_harness(
        tmp_path, name="demo", min_failures=min_failures, cooldown_hours=cooldown_hours
    )


def _write_failure(
    hive_path: Path, tmp_path: Path, harness: Path, run_id: str, feedback: str, at: str
) -> None:
    """Ingest a single minimal failing run with a precisely controlled timestamp.

    The trace carries ``harness``'s live version hash, as a real run writes it:
    auto-propose counts and analyses failures of the current version only, so a
    hand-written hash would be invisible to the guard chain under test.
    """
    spec = load_spec(harness)
    version = spec_version_hash(spec, harness)
    events = [
        {"run_id": run_id, "harness_name": spec.name, "harness_id": spec.id,
         "harness_version_hash": version, "seq": 0,
         "timestamp": at, "type": "run_started", "payload": {}},
        {"run_id": run_id, "harness_name": spec.name, "harness_id": spec.id,
         "harness_version_hash": version, "seq": 1,
         "timestamp": at, "type": "verification_result",
         "payload": {"verifier": "v", "passed": False, "feedback": feedback}},
        {"run_id": run_id, "harness_name": spec.name, "harness_id": spec.id,
         "harness_version_hash": version, "seq": 2,
         "timestamp": at, "type": "run_finished",
         "payload": {"status": "verify_failed", "turns": 1, "cost_usd": 0.01,
                     "duration_seconds": 0.1, "reason": ""}},
    ]
    trace_path = tmp_path / f"{run_id}.jsonl"
    trace_path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    with Hive(hive_path) as hive:
        hive.ingest_trace_file(trace_path)


def _seed_auto_proposal(hive_path: Path, harness: Path, *, feedback: str, created_at: str) -> str:
    """Insert an auto-triggered proposal with a precisely controlled created_at."""
    spec = load_spec(harness)
    from hiveloom.evolve.analyzer import FailureCluster, FailureReport

    report = FailureReport(
        harness_name=spec.name, total_runs=1, success_rate=0.0,
        clusters=[FailureCluster(kind="verdict", signature=feedback, count=1)],
    )
    with Hive(hive_path) as hive:
        record = create_proposal(
            hive, spec, harness, report, FakeStrongModel([_PAYLOAD]), trigger="auto"
        )
        hive.update_proposal(record.id, created_at=created_at)
    return record.id


def _fail_result() -> RunResult:
    return RunResult(status="verify_failed", run_id="run_current")


def test_min_failures_not_met_skips(tmp_path: Path):
    harness = _harness(tmp_path, min_failures=5)
    hive_path = tmp_path / "hive.db"
    now = datetime.now(UTC)
    for i in range(3):  # below the threshold of 5
        _write_failure(hive_path, tmp_path, harness, f"run_{i}", "same issue", now.isoformat())

    model = FakeStrongModel([])
    _maybe_auto_propose(load_spec(harness), harness, _fail_result(), hive_path, strong_model=model)

    with Hive(hive_path) as hive:
        assert hive.list_proposals(harness_name=load_spec(harness).identity) == []
    assert model.prompts == []


def test_earlier_versions_failures_do_not_open_the_gate(tmp_path: Path):
    """The gate counts what the report will carry. Counting pooled failures while
    analysing only the current version would pay for a strong-model call on an
    empty report."""
    harness = _harness(tmp_path, min_failures=1)
    hive_path = tmp_path / "hive.db"
    now = datetime.now(UTC).isoformat()
    for i in range(3):
        _write_failure(hive_path, tmp_path, harness, f"run_{i}", "same issue", now)
    construct.set_field(harness, "loop.max_turns", "9")  # new spec, new version hash

    model = FakeStrongModel([_PAYLOAD])
    _maybe_auto_propose(load_spec(harness), harness, _fail_result(), hive_path, strong_model=model)

    with Hive(hive_path) as hive:
        assert hive.list_proposals(harness_name=load_spec(harness).identity) == []
    assert model.prompts == []  # no paid call


def test_cooldown_not_expired_skips(tmp_path: Path):
    harness = _harness(tmp_path, min_failures=1, cooldown_hours=24.0)
    hive_path = tmp_path / "hive.db"
    now = datetime.now(UTC)

    _seed_auto_proposal(
        hive_path, harness, feedback="old issue",
        created_at=(now - timedelta(hours=1)).isoformat(),  # only 1h ago, cooldown is 24h
    )
    # Plenty of NEW failures (different signature) since the last auto-proposal —
    # min_failures is satisfied; only the cooldown should be the blocker.
    now_iso = now.isoformat()
    for i in range(5):
        _write_failure(hive_path, tmp_path, harness, f"run_{i}", _NEW_ISSUE, now_iso)

    model = FakeStrongModel([_PAYLOAD])
    _maybe_auto_propose(load_spec(harness), harness, _fail_result(), hive_path, strong_model=model)

    with Hive(hive_path) as hive:
        proposals = hive.list_proposals(harness_name=load_spec(harness).identity)
    assert len(proposals) == 1  # still just the seeded one
    assert model.prompts == []  # cooldown blocked before any model call


def test_cooldown_expired_proposes(tmp_path: Path):
    harness = _harness(tmp_path, min_failures=1, cooldown_hours=1.0)
    hive_path = tmp_path / "hive.db"
    now = datetime.now(UTC)

    _seed_auto_proposal(
        hive_path, harness, feedback="old issue",
        created_at=(now - timedelta(hours=2)).isoformat(),  # 2h ago, cooldown is 1h — expired
    )
    now_iso = now.isoformat()
    for i in range(5):
        _write_failure(hive_path, tmp_path, harness, f"run_{i}", _NEW_ISSUE, now_iso)

    model = FakeStrongModel([_PAYLOAD])
    _maybe_auto_propose(load_spec(harness), harness, _fail_result(), hive_path, strong_model=model)

    with Hive(hive_path) as hive:
        proposals = hive.list_proposals(harness_name=load_spec(harness).identity)
    assert len(proposals) == 2  # the seeded one plus a fresh one
    assert len(model.prompts) == 1  # the model was called this time


def test_successful_run_result_short_circuits(tmp_path: Path):
    harness = _harness(tmp_path, min_failures=1)
    hive_path = tmp_path / "hive.db"
    model = FakeStrongModel([])

    _maybe_auto_propose(
        load_spec(harness),
        harness,
        RunResult(status="success", run_id="run_ok"),
        hive_path,
        strong_model=model,
    )

    with Hive(hive_path) as hive:
        assert hive.list_proposals(harness_name=load_spec(harness).identity) == []
    assert model.prompts == []


def test_ungateable_auto_proposal_records_attempt_and_is_not_repaid(tmp_path: Path):
    """When an auto-draft gates to nothing, a terminal `rejected` row is still
    recorded so the cooldown/failure-window advances — otherwise every failing
    run past min_failures re-pays a strong-model call with no throttle."""
    harness = _harness(tmp_path, min_failures=1, cooldown_hours=24.0)
    hive_path = tmp_path / "hive.db"
    now = datetime.now(UTC).isoformat()
    _write_failure(hive_path, tmp_path, harness, "run_bad", "same issue", now)
    invalid_payload = json.dumps(
        {
            "rationale": "switch policy",
            "target": {"signal": "success_rate", "expect": "increase"},
            "yaml_changes": [{"path": "loop.policy", "value": "sequential_steps"}],
        }
    )
    model = FakeStrongModel([invalid_payload, invalid_payload])
    spec = load_spec(harness)

    # First failing run: the draft gates to nothing (sequential_steps needs a
    # non-empty loop.steps), but the attempt is persisted as a terminal
    # `rejected` row — not a can-never-apply pending row, and not nothing.
    _maybe_auto_propose(spec, harness, _fail_result(), hive_path, strong_model=model)
    with Hive(hive_path) as hive:
        rows = hive.list_proposals(harness_name=load_spec(harness).identity)
    assert len(rows) == 1
    assert rows[0]["status"] == "rejected"
    assert rows[0]["trigger"] == "auto"
    assert len(model.prompts) == 1

    # A second failing run inside the 24h cooldown must NOT re-pay the model.
    _write_failure(hive_path, tmp_path, harness, "run_bad2", "same issue", now)
    _maybe_auto_propose(spec, harness, _fail_result(), hive_path, strong_model=model)
    assert len(model.prompts) == 1


def test_a_run_inside_an_eval_batch_never_drafts(tmp_path: Path):
    """An eval batch is a measurement in progress; no paid draft from its cells."""
    harness = _harness(tmp_path, min_failures=1)
    hive_path = tmp_path / "hive.db"
    now_iso = datetime.now(UTC).isoformat()
    for i in range(3):
        _write_failure(hive_path, tmp_path, harness, f"run_{i}", _NEW_ISSUE, now_iso)

    model = FakeStrongModel([_PAYLOAD])
    _maybe_auto_propose(
        load_spec(harness),
        harness,
        _fail_result(),
        hive_path,
        strong_model=model,
        context={"eval_run_id": "eval_x", "eval_cell_id": "cell_1"},
    )
    with Hive(hive_path) as hive:
        assert hive.list_proposals(harness_name=load_spec(harness).identity) == []
    assert model.prompts == []

    # The same failures outside an eval batch do draft: the guard, not the setup.
    _maybe_auto_propose(load_spec(harness), harness, _fail_result(), hive_path, strong_model=model)
    with Hive(hive_path) as hive:
        assert len(hive.list_proposals(harness_name=load_spec(harness).identity)) == 1
