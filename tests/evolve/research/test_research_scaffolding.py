"""Meta-Harness trajectory inspection tools and structural + confined-code experiments."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fixture_paths import HARNESSES

from hiveloom.evolve import proposals as proposals_mod
from hiveloom.evolve.research.engine import DirectorSession, Engine
from hiveloom.evolve.research.program import init_program
from hiveloom.harness import construct
from hiveloom.logging.hive import Hive
from hiveloom.models.fake import text_response, tool_response
from hiveloom.models.provider import ModelProvider, ModelResponse
from hiveloom.spec.loader import load_spec
from hiveloom.spec.schema import SCAFFOLDING_MUTABLE

SIGNAL_LAB = HARNESSES / "signal-lab"


@pytest.fixture()
def lab(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("HIVELOOM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HIVELOOM_TRUST", "always")
    target = tmp_path / "signal-lab"
    shutil.copytree(SIGNAL_LAB, target, ignore=shutil.ignore_patterns(".hiveloom"))
    construct.set_value(target, "evolution.mutable", list(SCAFFOLDING_MUTABLE))
    return target


def _scaffolding_charter(**overrides) -> dict:
    charter = {
        "goal": "every lookup finds its invoice and normalizes ids deterministically",
        "holdout": 0.2,
        "levers": ["system_prompt", "tools", "skills", "loop.steps", "loop.policy"],
        "budget": {"usd": 1.0, "rounds": 3},
        "stop": {"goal": {"success_rate": 1.0}},
        "execution": {"tools": {"lookup_invoice": "allow"}},
        "models": {"director": "claude/claude-haiku-4-5"},
    }
    charter.update(overrides)
    return charter


class ScaffoldingDirector(ModelProvider):
    """Scripted director that uses search_traces, read_run_turn, read_candidate_file,
    verifies unconfined code is refused, and evolves a confined helper + skill."""

    def __init__(self) -> None:
        self._step = 0
        self.observed_search: dict | None = None
        self.observed_turn: dict | None = None
        self.observed_file: dict | None = None
        self.observed_refusal: dict | None = None

    def complete(self, *, system, messages, tools, config) -> ModelResponse:
        task_msg = next(
            (
                m["content"]
                for m in messages
                if m.get("role") == "user" and isinstance(m.get("content"), str)
            ),
            "",
        )
        all_results: list[str] = []
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        all_results.append(str(b.get("content", "")))

        step = len(all_results)
        if "interpret phase" in task_msg:
            if step == 0:
                return tool_response("brief", {}, call_id="i1")
            if step == 1:
                return tool_response(
                    "interpret",
                    {
                        "findings": ["Confined normalization fixed lookup_invoice errors."],
                        "next_focus": [],
                        "decision": "stop",
                        "stop_reason": "fixed",
                    },
                    call_id="i2",
                )
            return text_response("Interpreted.")

        if step == 0:
            return tool_response("brief", {}, call_id="s1")

        payload = json.loads(all_results[-1])
        if step == 1:
            self._base_prompt = payload["incumbent"]["spec"]["system_prompt"]
            return tool_response(
                "search_traces",
                {"query": "inv-", "status": "failed"},
                call_id="s2",
            )
        if step == 2:
            self.observed_search = payload
            run_id = payload["matches"][0]["run_id"]
            seq = payload["matches"][0]["seq"]
            return tool_response(
                "read_run_turn",
                {"run_id": run_id, "seq": seq, "window": 2},
                call_id="s3",
            )
        if step == 3:
            self.observed_turn = payload
            return tool_response(
                "read_candidate_file",
                {"candidate": "c0", "path": "harness.yaml"},
                call_id="s4",
            )
        if step == 4:
            self.observed_file = payload
            return tool_response(
                "register_hypothesis",
                {
                    "claim": "Normalize invoice ids with a confined helper and skill.",
                    "levers": ["system_prompt", "tools", "skills"],
                    "target": "tool_error:lookup_invoice",
                    "expect": "decrease",
                    "falsifier": "tool_error:lookup_invoice does not fall",
                },
                call_id="s5",
            )
        if step == 5:
            hyp_id = payload["registered"]
            self._hyp_id = hyp_id
            # Attempt to smuggle an unconfined validator change — engine must refuse!
            return tool_response(
                "design_experiment",
                {
                    "hypothesis_id": hyp_id,
                    "changes": [{"path": "system_prompt", "value": "test"}],
                    "code_changes": [
                        {"file": "validators/check.py", "source": "def validate(o, c): pass\n"}
                    ],
                },
                call_id="s6",
            )
        if step == 6:
            self.observed_refusal = payload
            rule = "Invoice ids are uppercase in the ledger: uppercase the invoice id first."
            return tool_response(
                "design_experiment",
                {
                    "hypothesis_id": self._hyp_id,
                    "changes": [
                        {
                            "path": "system_prompt",
                            "value": f"{self._base_prompt}\n\n{rule}",
                        },
                        {
                            "path": "tools.+",
                            "value": {
                                "code": "tools/confined/id_norm.py:normalize_inv",
                                "description": "Normalize invoice IDs to INV-NNNN.",
                                "confined": True,
                            },
                        },
                        {"path": "skills", "value": ["invoice-id-rules"]},
                    ],
                    "code_changes": [
                        {
                            "file": "tools/confined/id_norm.py",
                            "source": (
                                "import re\n"
                                "from hiveloom.tools import tool\n\n"
                                "@tool(description='Normalize invoice IDs to INV-NNNN.')\n"
                                "def normalize_inv(raw: str) -> str:\n"
                                "    digits = re.sub(r'\\D', '', raw)\n"
                                "    return f'INV-{int(digits):04d}' if digits else raw\n"
                            ),
                        }
                    ],
                    "prose_changes": [
                        {
                            "file": "skills/invoice-id-rules/SKILL.md",
                            "source": (
                                "---\n"
                                "name: invoice-id-rules\n"
                                "description: Canonical INV-NNNN normalization rules.\n"
                                "---\n\n"
                                "Always strip `#` and zero-pad invoice numbers to 4 digits.\n"
                            ),
                        }
                    ],
                },
                call_id="s7",
            )
        return text_response("Designed scaffolding experiment.")


def test_director_trajectory_search_and_scaffolding_promotion(lab: Path):
    program = init_program(lab, "scaffold", _scaffolding_charter())
    director = ScaffoldingDirector()
    engine = Engine(program, director_provider=director)
    engine.run()

    assert director.observed_search is not None
    assert len(director.observed_search["matches"]) >= 1
    assert director.observed_turn is not None
    assert len(director.observed_turn["events"]) >= 1
    assert director.observed_file is not None
    assert "harness.yaml" in director.observed_file["available_files"]
    # Unconfined validator edit was refused cleanly!
    assert director.observed_refusal is not None
    assert "refused" in director.observed_refusal
    assert "tools/confined/" in director.observed_refusal["refused"]

    state = program.load_state()
    [experiment] = state["experiments"]
    assert experiment["verdict"] == "confirmed" and experiment["kept"]
    assert experiment["prose_changes"][0]["file"] == "skills/invoice-id-rules/SKILL.md"
    assert experiment["code_changes"][0]["file"] == "tools/confined/id_norm.py"

    # Promotion queued YAML + skill prose + confined Python helper!
    promo = state["promotion"]
    assert promo["status"] == "pending"
    assert promo["changes"] == 5  # 3 yaml paths + 1 prose file + 1 confined code file

    with Hive() as hive:
        applied = proposals_mod.apply_proposal_by_id(
            hive,
            lab,
            promo["proposal_id"],
            approve_confined_code=lambda _: True,
            approve_prose=lambda _: True,
        )
    assert applied.changed is True
    assert (lab / "tools" / "confined" / "id_norm.py").is_file()
    assert (lab / "skills" / "invoice-id-rules" / "SKILL.md").is_file()
    live_spec = load_spec(lab)
    assert "invoice-id-rules" in live_spec.skills
    assert any(getattr(t, "confined", None) is True for t in live_spec.tools)


def test_director_tools_enforce_holdout_isolation_and_path_bounds(lab: Path):
    program = init_program(lab, "iso", _scaffolding_charter())
    engine = Engine(program, director_provider=ScaffoldingDirector())
    # Run baseline only so working runs exist.
    engine.step()
    state = program.load_state()
    session = DirectorSession(engine, state, "hypothesize")

    # Trying to read a non-working run id or private candidate path is refused.
    bad_turn = json.loads(session.call("read_run_turn", {"run_id": "run_sealed_fake"}))
    assert "not a working-split run" in bad_turn["refused"]

    bad_path = json.loads(session.call("read_candidate_file", {"candidate": "c0", "path": ".env"}))
    assert "refused" in bad_path

    bad_outside = json.loads(
        session.call("read_candidate_file", {"candidate": "c0", "path": "README.md"})
    )
    assert "outside readable behavioral paths" in bad_outside["refused"]
