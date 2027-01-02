"""Continuous usage harvesting, credential scrubbing, tool replay, and holdout isolation."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from hiveloom.cli import app
from hiveloom.evolve.autopilot import LivingDataset
from hiveloom.evolve.research.execution import ReplayStore
from hiveloom.harness import construct
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.runtime import runner
from hiveloom.spec.loader import load_spec
from hiveloom.spec.schema import ALWAYS_FROZEN

cli = CliRunner()


def _setup_harness(tmp_path: Path, *, autopilot_enabled: bool = True) -> Path:
    harness = tmp_path / "harvester-demo"
    construct.init_harness(harness, name="harvester-demo", task="Return JSON summary.")
    construct.add_validator(harness, builtin="regex_match", pattern=r"^OK:")
    construct.set_value(harness, "loop.require_verification", True)
    construct.set_value(harness, "verify.on_fail.max_retries", 1)
    construct.set_value(harness, "logging.redact", ["SECRET-[0-9]+"])
    if autopilot_enabled:
        construct.set_value(harness, "evolution.autopilot.enabled", True)
    return harness


def test_autopilot_config_is_always_frozen_and_omitted_when_default(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    assert "evolution.autopilot" in ALWAYS_FROZEN
    plain = tmp_path / "plain"
    construct.init_harness(plain, name="plain", task="Plain task.")
    assert "autopilot:" not in (plain / "harness.yaml").read_text(encoding="utf-8")


def test_harvests_failures_friction_replay_and_scrubs_secrets(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HIVELOOM_HOME", str(home))
    monkeypatch.setenv("HIVELOOM_DB", str(home / "hive.db"))
    harness = _setup_harness(tmp_path)
    (harness / "sample.txt").write_text("file contents SECRET-9999", encoding="utf-8")
    construct.add_tool(harness, builtin="file_read")

    # 1. Failing run containing a configured secret AND an API-key credential:
    #    must land in working.jsonl, scrubbed!
    fail_provider = FakeModelProvider(
        [
            text_response("WRONG"),
            text_response("STILL WRONG"),
        ]
    )
    res_fail = runner.run_harness(
        harness,
        "Process SECRET-1234 with key sk-ant-abcdefghijklmnopqrstuvwxyz123456",
        provider=fail_provider,
        literal_input=True,
    )
    assert res_fail.status == "verify_failed"

    ds = LivingDataset(harness)
    work = ds.working()
    assert len(work) == 1
    assert work[0].provenance == "harvest_failure"
    assert "SECRET-1234" not in work[0].input
    assert "sk-ant-" not in work[0].input
    assert "[REDACTED]" in work[0].input

    # 2. High-friction recovered run (first answer fails regex_match, retry passes,
    #    and calls file_read): harvested as harvest_friction + recorded in replay.jsonl!
    friction_provider = FakeModelProvider(
        [
            tool_response("file_read", {"path": "sample.txt"}, call_id="c1"),
            text_response("bad first pass"),
            text_response("OK: recovered summary"),
        ]
    )
    res_fric = runner.run_harness(
        harness,
        "Summarize sample.txt",
        provider=friction_provider,
        literal_input=True,
    )
    assert res_fric.status == "success"
    work = ds.working()
    assert len(work) == 2
    assert work[1].provenance == "harvest_friction"
    assert "verifier_retry" in work[1].failure_signature

    store = ReplayStore(ds.replay_path)
    rec = store.lookup("file_read", {"path": "sample.txt"})
    assert rec is not None
    assert "SECRET-9999" not in rec["content"]
    assert "[REDACTED]" in rec["content"]

    # 3. Clean first-pass success seeds cold-start regression anchors.
    clean_provider = FakeModelProvider([text_response("OK: clean pass")])
    res_clean = runner.run_harness(
        harness,
        "Clean distinct customer request alpha beta gamma",
        provider=clean_provider,
        literal_input=True,
    )
    assert res_clean.status == "success"
    assert len(ds.regression()) == 1
    assert ds.regression()[0].provenance == "graduated"

    # 4. Near-duplicate of a regression holdout case is refused from working.jsonl!
    spec = load_spec(harness)
    dup_case, reason = ds.add_working_case(
        spec,
        input_text="Clean distinct customer request alpha beta gamma!",
        provenance="harvest_failure",
    )
    assert dup_case is None
    assert "regression_holdout" in reason

    # 5. Eval runs (context={"eval_run_id": ...}) are NEVER harvested!
    eval_provider = FakeModelProvider([text_response("WRONG"), text_response("WRONG")])
    runner.run_harness(
        harness,
        "Synthetic eval probe input that must not pollute dataset",
        provider=eval_provider,
        literal_input=True,
        context={"eval_run_id": "eval_batch_1"},
    )
    assert all("Synthetic eval probe" not in c.input for c in ds.working())

    # 6. CLI `hiveloom outcome <run_id> failure` overrides a clean run into working.jsonl,
    #    and `outcome <run_id> success` moves a case into regression.jsonl!
    out_res = cli.invoke(
        app,
        ["outcome", res_clean.run_id, "failure", "--detail", "missed key fact", "--json"],
    )
    assert out_res.exit_code == 0, out_res.stdout
    assert json.loads(out_res.stdout)["ok"] is True
    assert len(ds.regression()) == 0
    assert any(c.provenance == "outcome_failure" for c in ds.working())

    out_ok = cli.invoke(
        app,
        ["outcome", res_fric.run_id, "success", "--detail", "human verified", "--json"],
    )
    assert out_ok.exit_code == 0, out_ok.stdout
    assert any(c.provenance == "outcome_success" for c in ds.regression())
