"""Autopilot milestone triggering, tiered auto-promotion, and live auto-rollback."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fixture_paths import HARNESSES
from typer.testing import CliRunner

from hiveloom.cli import app
from hiveloom.evolve.autopilot import (
    LivingDataset,
    autopilot_status,
    maybe_autopilot_tick,
    run_autopilot_cycle,
    should_trigger_autopilot,
)
from hiveloom.harness import construct
from hiveloom.logging.trace import spec_version_hash
from hiveloom.models.fake import FakeModelProvider, text_response, tool_response
from hiveloom.models.provider import ModelProvider, ModelResponse
from hiveloom.runtime import runner
from hiveloom.spec.loader import load_spec
from hiveloom.spec.schema import SCAFFOLDING_MUTABLE

SIGNAL_LAB = HARNESSES / "signal-lab"
cli = CliRunner()


class AutopilotTestDirector(ModelProvider):
    """Proposes an uppercase-invoice rule + confined Python helper + skill."""

    def __init__(self, *, include_confined_tool: bool = True) -> None:
        self.include_confined_tool = include_confined_tool

    def complete(self, *, system, messages, tools, config) -> ModelResponse:
        task_msg = next(
            (
                m["content"]
                for m in messages
                if m.get("role") == "user" and isinstance(m.get("content"), str)
            ),
            "",
        )
        results: list[str] = []
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        results.append(str(b.get("content", "")))
        step = len(results)
        if "interpret phase" in task_msg:
            if step == 0:
                return tool_response("brief", {}, call_id="i1")
            if step == 1:
                return tool_response(
                    "interpret",
                    {
                        "findings": ["Uppercasing invoice IDs fixed lookup errors."],
                        "next_focus": [],
                        "decision": "stop",
                        "stop_reason": "goal met",
                    },
                    call_id="i2",
                )
            return text_response("done")

        if step == 0:
            return tool_response("brief", {}, call_id="h1")
        if step == 1:
            brief = json.loads(results[0])
            self._base_prompt = brief["incumbent"]["spec"]["system_prompt"]
            levers = ["system_prompt", "skills"]
            if self.include_confined_tool:
                levers.append("tools")
            return tool_response(
                "register_hypothesis",
                {
                    "claim": "Uppercase invoice ids and add normalization skill/tool.",
                    "levers": levers,
                    "target": "success_rate",
                    "expect": "increase",
                    "falsifier": "success_rate does not rise",
                },
                call_id="h2",
            )
        if step == 2:
            hyp_id = json.loads(results[1])["registered"]
            rule = "Invoice ids are uppercase in the ledger: uppercase the invoice id first."
            changes = [
                {"path": "system_prompt", "value": f"{self._base_prompt}\n\n{rule}"},
                {"path": "skills", "value": ["inv-format"]},
            ]
            code_changes = None
            if self.include_confined_tool:
                changes.append(
                    {
                        "path": "tools.+",
                        "value": {
                            "code": "tools/confined/fmt_inv.py:fmt_inv",
                            "description": "Format invoice id.",
                            "confined": True,
                        },
                    }
                )
                code_changes = [
                    {
                        "file": "tools/confined/fmt_inv.py",
                        "source": (
                            "from hiveloom.tools import tool\n\n"
                            "@tool(description='Format invoice id.')\n"
                            "def fmt_inv(raw: str) -> str:\n"
                            "    return raw.strip().upper()\n"
                        ),
                    }
                ]
            return tool_response(
                "design_experiment",
                {
                    "hypothesis_id": hyp_id,
                    "changes": changes,
                    "code_changes": code_changes,
                    "prose_changes": [
                        {
                            "file": "skills/inv-format/SKILL.md",
                            "source": (
                                "---\n"
                                "name: inv-format\n"
                                "description: Uppercase invoice ID formatting.\n"
                                "---\n\n"
                                "Format all invoice IDs in uppercase.\n"
                            ),
                        }
                    ],
                },
                call_id="h3",
            )
        return text_response("submitted")


@pytest.fixture()
def autopilot_lab(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv("HIVELOOM_HOME", str(home))
    monkeypatch.setenv("HIVELOOM_DB", str(home / "hive.db"))
    monkeypatch.setenv("HIVELOOM_TRUST", "always")

    target = tmp_path / "signal-lab"
    shutil.copytree(SIGNAL_LAB, target, ignore=shutil.ignore_patterns(".hiveloom"))
    construct.set_value(target, "evolution.mutable", list(SCAFFOLDING_MUTABLE))
    construct.set_value(target, "evolution.autopilot.enabled", True)
    construct.set_value(target, "evolution.autopilot.min_failures", 2)
    construct.set_value(target, "evolution.autopilot.rounds_per_cycle", 2)
    construct.set_value(target, "evolution.autopilot.rollback_window_runs", 4)
    construct.set_value(
        target, "evolution.autopilot.tool_modes", {"lookup_invoice": "allow"}
    )
    return target


def _seed_usage_runs(lab: Path) -> None:
    """Run real inputs on signal-lab so harvesting populates working + regression + replay."""
    # Distinct uppercase IDs pass on v0 -> land in regression.jsonl!
    for inv in ("INV-1007", "INV-1009", "INV-1012"):
        res = runner.run_harness(
            lab,
            f"What is the amount of {inv}?",
            literal_input=True,
        )
        assert res.status == "success"

    # 6 distinct lowercase IDs fail on v0 -> land in working.jsonl!
    from hiveloom.evolve.autopilot import pause_autopilot

    pause_autopilot(lab, paused=True)
    for inv in ("inv-1001", "inv-1002", "inv-1003", "inv-1005", "inv-1006", "inv-1008"):
        res = runner.run_harness(lab, f"Please check {inv} for billing.", literal_input=True)
        assert res.status == "verify_failed"
    pause_autopilot(lab, paused=False)


def test_autopilot_auto_confirmed_promotes_and_live_regression_auto_rolls_back(
    autopilot_lab: Path,
):
    v0_hash = spec_version_hash(load_spec(autopilot_lab), autopilot_lab)
    _seed_usage_runs(autopilot_lab)

    ds = LivingDataset(autopilot_lab)
    assert len(ds.working()) == 6
    assert len(ds.regression()) == 3

    fire, reason = should_trigger_autopilot(load_spec(autopilot_lab), autopilot_lab)
    assert fire is True
    assert "failures_threshold" in reason

    # Non-blocking tick invokes spawn_fn without blocking run_harness!
    spawned_calls: list[Path] = []
    tick = maybe_autopilot_tick(
        load_spec(autopilot_lab),
        autopilot_lab,
        spawn_fn=lambda base, **_: (spawned_calls.append(base) or {"spawned": True, "pid": 999}),
    )
    assert tick == {"spawned": True, "pid": 999}
    assert len(spawned_calls) == 1

    # Run the autopilot optimization cycle synchronously with our scripted director!
    open_cases = {case.id for case in ds.working()}
    outcome = run_autopilot_cycle(
        autopilot_lab,
        director_provider=AutopilotTestDirector(include_confined_tool=True),
    )
    assert outcome["ok"] is True
    promo = outcome["promotion"]
    assert promo["promoted"] is True
    assert promo["from_version"] == v0_hash
    v1_hash = spec_version_hash(load_spec(autopilot_lab), autopilot_lab)
    assert promo["to_version"] == v1_hash
    assert v1_hash != v0_hash
    assert (autopilot_lab / "tools" / "confined" / "fmt_inv.py").is_file()
    assert (autopilot_lab / "skills" / "inv-format" / "SKILL.md").is_file()
    # What a person reviews: counts for both splits, and one open case it fixes.
    comparison = outcome["comparison"]
    assert comparison["open"] == {"cases": 6, "before": 0, "after": 6, "worse": 0}
    assert comparison["sealed"]["cases"] == 3 and comparison["sealed"]["worse"] == 0
    fixed = comparison["fixed_case"]
    assert fixed["case_id"] in open_cases
    assert fixed["before"] != fixed["after"]
    assert comparison["changes"] and all(comparison["changes"])
    # Up to 2 working cases graduated into regression holdout!
    assert len(ds.regression()) == 5

    # Previously failing lowercase invoice now SUCCEEDS on live promoted v1!
    fixed_run = runner.run_harness(
        autopilot_lab, "Please check inv-1004 for billing.", literal_input=True
    )
    assert fixed_run.status == "success"

    # Now simulate 4 catastrophic failing live runs on v1 (reaching rollback_window_runs=4)
    # using a failing provider override to trigger automatic rollback to v0!
    for i in range(4):
        bad_provider = FakeModelProvider([text_response("BROKEN"), text_response("BROKEN")])
        bad_res = runner.run_harness(
            autopilot_lab,
            f"Bad live input {i}",
            provider=bad_provider,
            literal_input=True,
        )
        assert bad_res.status == "verify_failed"

    # Live auto-rollback restored v0 byte-for-byte and removed v1-only files!
    after_rb_hash = spec_version_hash(load_spec(autopilot_lab), autopilot_lab)
    assert after_rb_hash == v0_hash
    assert not (autopilot_lab / "tools" / "confined" / "fmt_inv.py").exists()
    assert not (autopilot_lab / "skills" / "inv-format" / "SKILL.md").exists()

    st = autopilot_status(autopilot_lab)
    assert st["rollbacks"] == 1
    assert st["active_promotion"] is None


def test_autopilot_declarative_mode_queues_python_helpers_and_cli_commands_work(
    autopilot_lab: Path,
):
    construct.set_value(autopilot_lab, "evolution.autopilot.mode", "auto_declarative")
    v0_hash = spec_version_hash(load_spec(autopilot_lab), autopilot_lab)
    _seed_usage_runs(autopilot_lab)

    # 1. With confined Python helper in proposal, auto_declarative mode queues it instead!
    outcome = run_autopilot_cycle(
        autopilot_lab,
        director_provider=AutopilotTestDirector(include_confined_tool=True),
    )
    assert outcome["promotion"]["promoted"] is False
    assert outcome["promotion"]["action"] == "queued_confined_code_in_declarative_mode"
    assert spec_version_hash(load_spec(autopilot_lab), autopilot_lab) == v0_hash

    # 2. Pure declarative (prompt + skill, no Python code) auto-promotes in auto_declarative!
    outcome_decl = run_autopilot_cycle(
        autopilot_lab,
        director_provider=AutopilotTestDirector(include_confined_tool=False),
    )
    assert outcome_decl["promotion"]["promoted"] is True
    assert outcome_decl["promotion"]["action"] == "auto_promoted_auto_declarative"
    v1_hash = spec_version_hash(load_spec(autopilot_lab), autopilot_lab)
    assert v1_hash != v0_hash

    # 3. Verify CLI `autopilot status`, `pause`, `resume`, and `rollback` commands (`--json`)!
    res_status = cli.invoke(app, ["autopilot", "status", str(autopilot_lab), "--json"])
    assert res_status.exit_code == 0, res_status.stdout
    assert json.loads(res_status.stdout)["cycles"] == 2

    res_pause = cli.invoke(app, ["autopilot", "pause", str(autopilot_lab), "--json"])
    assert res_pause.exit_code == 0 and json.loads(res_pause.stdout)["paused"] is True

    res_resume = cli.invoke(app, ["autopilot", "resume", str(autopilot_lab), "--json"])
    assert res_resume.exit_code == 0 and json.loads(res_resume.stdout)["paused"] is False

    res_rb = cli.invoke(app, ["autopilot", "rollback", str(autopilot_lab), "--json"])
    assert res_rb.exit_code == 0, res_rb.stdout
    assert json.loads(res_rb.stdout)["to_version"] == v0_hash
    assert spec_version_hash(load_spec(autopilot_lab), autopilot_lab) == v0_hash
