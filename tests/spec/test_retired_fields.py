"""Harnesses written by a release that had a field this one removed.

hiveloom 1.2 to 1.4 had `delegation`, and wrote its block into every
harness.yaml. Those folders must keep loading, keep the version their run
history is filed under, and lose the leftovers only when asked to.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from hiveloom import migrate_harness
from hiveloom.cli import app
from hiveloom.errors import ExitCode, SpecError
from hiveloom.harness import construct
from hiveloom.logging.hive import Hive
from hiveloom.logging.trace import TraceWriter, spec_version_hash
from hiveloom.spec.loader import dump_spec, load_spec, spec_to_dict, spec_warnings
from hiveloom.spec.schema import HarnessSpec

runner = CliRunner()

DEFAULT_BLOCK = {
    "enabled": False,
    "directory": "local",
    "when": ["model_choice"],
    "min_peer_success_rate": 0.0,
    "min_peer_runs": 0,
    "max_depth": 2,
    "budget_share": 0.5,
    "exclude": [],
}
DEFAULT_MUTABLE = [
    "system_prompt", "loop.max_turns", "loop.policy", "context.strategy", "tools",
    "memory.entries", "delegation",
]
BASE = {
    "schema_version": "0.2.0",
    "name": "written-by-1-4",
    "id": "hl-0123456789ab",
    "description": "A harness an earlier release wrote.",
    "system_prompt": "Answer briefly.",
}


def _document(**changes: Any) -> dict[str, Any]:
    return {**copy.deepcopy(BASE), "delegation": dict(DEFAULT_BLOCK), **changes}


def _write(directory: Path, raw: dict[str, Any], header: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "harness.yaml"
    path.write_text(header + yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


# The version hiveloom 1.4.0 itself computed for each document.
RECORDED = {
    "no-block": (BASE, "5ead3a5650fd"),
    "default-block": (_document(), "5ead3a5650fd"),
    "default-lists": (
        _document(evolution={"mutable": DEFAULT_MUTABLE, "frozen": ["guardrails", "model"]}),
        "5ead3a5650fd",
    ),
    "own-mutable-list": (
        _document(evolution={"mutable": ["system_prompt", "delegation", "tools"]}),
        "ad8c599fad7b",
    ),
    "frozen": (
        _document(
            evolution={"mutable": ["tools"], "frozen": ["guardrails", "model", "delegation"]}
        ),
        "4a36449aad01",
    ),
}


@pytest.mark.parametrize(("raw", "version"), RECORDED.values(), ids=RECORDED)
def test_an_old_harness_keeps_the_version_its_runs_are_filed_under(
    tmp_path: Path, raw: dict[str, Any], version: str
):
    path = _write(tmp_path, raw)
    assert spec_version_hash(load_spec(path), tmp_path) == version


def test_the_hash_of_a_plain_spec_is_pinned():
    """Any change to these bytes orphans every harness's run history."""
    spec = HarnessSpec(name="x", description="d", system_prompt="p")
    assert spec_version_hash(spec) == "0fd541eda8d6"


@pytest.mark.parametrize("path", ["delegation", "delegation.min_peer_runs"])
def test_retired_paths_leave_the_evolution_lists(tmp_path: Path, path: str):
    evolution = {"mutable": ["tools", path], "frozen": ["guardrails", "model", path]}
    spec = load_spec(_write(tmp_path, _document(evolution=evolution)))

    assert spec.evolution.mutable == ["tools"]
    assert spec.evolution.frozen == ["guardrails", "model"]


def test_nothing_writes_the_block_back(tmp_path: Path):
    spec = load_spec(_write(tmp_path, _document(evolution={"mutable": DEFAULT_MUTABLE})))

    assert "delegation" not in spec_to_dict(spec)
    assert "delegation" not in dump_spec(spec)
    assert "delegation" not in spec.model_dump_json()
    assert "delegation" not in json.dumps(HarnessSpec.model_json_schema())


def test_only_an_enabled_block_is_worth_a_warning(tmp_path: Path):
    """The default block is in every 1.4 harness; warning there would be noise."""
    quiet = load_spec(_write(tmp_path / "quiet", _document()))
    assert not [line for line in spec_warnings(quiet) if "delegation" in line]

    block = {**DEFAULT_BLOCK, "enabled": True, "when": ["on_start"]}
    _write(tmp_path / "loud", _document(delegation=block))
    [warning] = [
        line for line in spec_warnings(load_spec(tmp_path / "loud")) if "delegation" in line
    ]
    assert "no longer supports" in warning and "hiveloom migrate" in warning

    result = runner.invoke(app, ["validate", str(tmp_path / "loud"), "--json"])
    assert result.exit_code == ExitCode.OK, result.output
    assert warning in json.loads(result.output)["warnings"]


def test_another_unknown_field_is_still_an_error(tmp_path: Path):
    with pytest.raises(SpecError, match="delegations"):
        load_spec(_write(tmp_path, {**BASE, "delegations": {}}))


# --------------------------------------------------------------------------- #
# migrate
# --------------------------------------------------------------------------- #
def test_migrate_drops_the_field_and_keeps_the_version(tmp_path: Path):
    raw = _document(evolution={"mutable": DEFAULT_MUTABLE, "frozen": ["guardrails", "model"]})
    path = _write(tmp_path, raw, header="# evolved: 3\n")

    result = runner.invoke(app, ["migrate", str(tmp_path), "--json"])

    assert result.exit_code == ExitCode.OK, result.output
    receipt = json.loads(result.output)
    assert receipt["changed"] is True
    assert receipt["removed_fields"] == ["delegation", "evolution.mutable"]
    assert receipt["behavior_hash_after"] == receipt["behavior_hash_before"]
    assert receipt["behavior_hash_before"] == RECORDED["default-lists"][1]
    written = path.read_text()
    assert written.startswith("# evolved: 3\n")  # the evolution counter lives there
    assert "delegation" not in written
    assert migrate_harness(path).changed is False


def test_migrate_reports_a_new_version_when_a_custom_list_named_the_field(tmp_path: Path):
    path = _write(tmp_path, RECORDED["own-mutable-list"][0])
    receipt = migrate_harness(path)

    assert receipt.behavior_hash_before == RECORDED["own-mutable-list"][1]
    assert receipt.behavior_hash_after == spec_version_hash(load_spec(path), tmp_path)
    assert receipt.behavior_hash_after != receipt.behavior_hash_before


# --------------------------------------------------------------------------- #
# construct
# --------------------------------------------------------------------------- #
def test_an_edit_cleans_the_document_and_records_the_version_on_disk(tmp_path: Path):
    path = _write(tmp_path, RECORDED["own-mutable-list"][0])
    construct.set_field(tmp_path, "system_prompt", "Answer in one line.")

    assert "delegation" not in path.read_text()
    log = tmp_path / construct.TRACE_SUBDIR / construct.CONSTRUCTION_LOG
    entry = json.loads(log.read_text().splitlines()[-1])
    assert entry["old_version_hash"] == RECORDED["own-mutable-list"][1]
    assert entry["new_version_hash"] == spec_version_hash(load_spec(path), tmp_path)


def test_setting_a_retired_field_says_so(tmp_path: Path):
    path = _write(tmp_path, _document())
    before = path.read_bytes()

    result = runner.invoke(
        app, ["set", "delegation.enabled", "true", "--dir", str(tmp_path), "--json"]
    )

    assert result.exit_code == ExitCode.SPEC_ERROR
    assert "no longer supports" in result.output
    assert path.read_bytes() == before


# --------------------------------------------------------------------------- #
# journals
# --------------------------------------------------------------------------- #
def test_an_old_journal_ingests_and_its_lineage_reads(tmp_path: Path):
    def run(run_id: str, *middle: tuple[str, dict[str, Any]], **started: Any) -> Path:
        writer = TraceWriter(tmp_path, run_id=run_id, harness_name="h", version_hash="v1")
        writer.emit("run_started", input="task", policy="react", model="fake", **started)
        for kind, payload in middle:
            writer.emit(kind, **payload)
        writer.emit("run_finished", status="success", reason="", turns=1, cost_usd=0.01,
                    duration_seconds=1.0, output="ok", delegations=[], referrals=[],
                    delegated_cost_usd=0.0)
        return writer.path

    paths = [
        run(
            "run_parent",
            ("delegation_selected", {"mode": "on_start", "harness": "peer"}),
            ("delegation_finished", {"harness": "peer", "status": "success"}),
        ),
        run("run_child", lineage={"kind": "delegation", "parent_run_id": "run_parent"}),
    ]
    with Hive() as hive:
        for path in paths:
            assert hive.ingest_trace_file(path)
        [child] = hive.lineage("run_parent")["children"]
        assert (child["run_id"], child["lineage_kind"]) == ("run_child", "delegation")

    shown = runner.invoke(app, ["lineage", "run_parent"])
    assert shown.exit_code == ExitCode.OK, shown.output
    assert "run_child" in shown.output
