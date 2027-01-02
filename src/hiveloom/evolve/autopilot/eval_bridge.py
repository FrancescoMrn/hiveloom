"""Bridges a harness's living dataset into a self-contained research program.

Writes an ephemeral eval contract inside the autopilot program folder and each
candidate's ``.autopilot_eval/`` directory (never touching the live harness
root), preserving the exact ``working.jsonl`` / sealed ``regression.jsonl``
split and recorded ``replay.jsonl`` tool responses.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from hiveloom.errors import SpecError
from hiveloom.evals import EvalCase, ScorerOutput
from hiveloom.evolve.research.charter import Charter
from hiveloom.evolve.research.contract import Contract, applies, check_deterministic
from hiveloom.evolve.research.execution import classify, resolve
from hiveloom.evolve.research.program import Program, program_key, program_root
from hiveloom.evolve.research.service import SCAFFOLDING_LEVERS, director_selector
from hiveloom.harness import construct
from hiveloom.logging.hive import Hive
from hiveloom.logging.metrics import RunMetric
from hiveloom.logging.trace import spec_version_hash
from hiveloom.runtime.safety import trust
from hiveloom.spec.loader import harness_path, load_spec
from hiveloom.spec.schema import HarnessSpec

from .dataset import LivingDataset

AUTOPILOT_EVAL_DIR = ".autopilot_eval"
AUTOPILOT_EVAL_REL = f"{AUTOPILOT_EVAL_DIR}/eval.yaml"
_METRIC_SOURCE = "hiveloom-autopilot"
_OUTCOME_SOURCE = "autopilot-contract"

_EXTENSION_SOURCE = '''"""Registered by hiveloom autopilot for a cycle's living dataset eval."""

from hiveloom.evolve.autopilot.eval_bridge import register


def hiveloom_extension(hive):
    register(hive)
'''


class _LivingCasesLoader:
    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> list[EvalCase]:
        rows: list[EvalCase] = []
        if not self._path.is_file():
            return rows
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(EvalCase.model_validate(json.loads(line)))
        return rows


def _make_scorer(params: dict[str, Any], _build_ctx: Any):
    contract_file = str(params.get("contract") or "").strip()
    hive_file = str(params.get("hive_path") or "").strip() or None
    contract: Contract | None = None
    if contract_file and Path(contract_file).is_file():
        raw = yaml.safe_load(Path(contract_file).read_text(encoding="utf-8")) or {}
        if raw.get("criteria"):
            contract = Contract.model_validate(raw)

    def score(context) -> ScorerOutput:
        passed = context.run_result.status == "success"
        failed_criteria: list[str] = []
        expected = dict(context.expected or {})
        if passed and contract is not None:
            for criterion in contract.criteria:
                if criterion.check.deterministic and applies(criterion, expected):
                    ok = check_deterministic(
                        criterion, context.run_result.output or "", expected
                    )
                    if ok is False:
                        passed = False
                        failed_criteria.append(criterion.id)
        if failed_criteria:
            try:
                with Hive(hive_file) as hive:
                    hive.record_outcome(
                        context.run_result.run_id,
                        "failure",
                        source=_OUTCOME_SOURCE,
                        detail="failed criteria: " + ", ".join(failed_criteria),
                    )
            except Exception:  # noqa: BLE001 - scorer diagnostic must not crash eval batch
                pass
        metric = RunMetric(
            run_id=context.run_result.run_id,
            name="autopilot.pass",
            value=1.0 if passed else 0.0,
            direction="maximize",
            unit="ratio",
            source=_METRIC_SOURCE,
            scope="case",
        )
        return ScorerOutput(metrics=[metric])

    return score


def register(hive: Any) -> None:
    from hiveloom.harness.catalog import ParamSpec

    hive.register_dataset(
        "autopilot_cases",
        lambda params, _ctx: _LivingCasesLoader(Path(str(params["file"]))),
        description="Living working and regression cases harvested by autopilot.",
        params=[ParamSpec(name="file", type="str", required=True)],
    )
    hive.register_scorer(
        "autopilot_scorer",
        _make_scorer,
        description="Deterministic verification and contract scorer for autopilot cycles.",
        params=[
            ParamSpec(name="contract", type="str", required=False, default=""),
            ParamSpec(name="hive_path", type="str", required=False, default=""),
        ],
    )


def _auto_execution_policy(
    spec: HarnessSpec, base_dir: Path, replay_path: Path
) -> dict[str, Any]:
    """Classify unclassified tools safely for unattended execution.

    Precedence:
    1. ``spec.evolution.autopilot.tool_modes``
    2. ``<harness>/research.yaml`` ``execution`` block (when present)
    3. ``replay`` when recorded in ``replay.jsonl``, otherwise ``deny``.
    """
    existing_tools: dict[str, str] = {}
    existing_mcp: dict[str, Any] = {}
    research_yaml = base_dir / "research.yaml"
    if research_yaml.is_file():
        try:
            raw_charter = yaml.safe_load(research_yaml.read_text(encoding="utf-8")) or {}
            exec_cfg = raw_charter.get("execution") or {}
            if isinstance(exec_cfg.get("tools"), dict):
                existing_tools.update({str(k): str(v) for k, v in exec_cfg["tools"].items()})
            if isinstance(exec_cfg.get("mcp"), dict):
                existing_mcp.update(exec_cfg["mcp"])
        except yaml.YAMLError:
            pass
    existing_tools.update(spec.evolution.autopilot.tool_modes)

    recorded_tools: set[str] = set()
    if replay_path.is_file():
        for line in replay_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    recorded_tools.add(str(json.loads(line).get("name") or ""))
                except json.JSONDecodeError:
                    continue
    tools_policy: dict[str, str] = {}
    mcp_policy: dict[str, Any] = {}
    for entry in classify(spec):
        if entry.kind == "mcp":
            if entry.name in existing_mcp:
                mcp_policy[entry.name] = existing_mcp[entry.name]
            else:
                prefix = f"mcp__{entry.name}__"
                has_rec = any(t.startswith(prefix) for t in recorded_tools)
                mcp_policy[entry.name] = "replay" if has_rec else "deny"
            continue
        if entry.name in existing_tools:
            tools_policy[entry.name] = existing_tools[entry.name]
        elif entry.default is None:
            tools_policy[entry.name] = "replay" if entry.name in recorded_tools else "deny"
    out: dict[str, Any] = {}
    if tools_policy:
        out["tools"] = tools_policy
    if mcp_policy:
        out["mcp"] = mcp_policy
    return out


def _write_candidate_eval(
    candidate_dir: Path,
    cases_file: Path,
    contract_path: Path | None,
    hive_path: str | Path | None,
) -> Path:
    folder = candidate_dir / AUTOPILOT_EVAL_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "autopilot_ext.py").write_text(_EXTENSION_SOURCE, encoding="utf-8")
    eval_doc = {
        "schema_version": 1,
        "harness": "..",
        "extensions": ["autopilot_ext.py"],
        "dataset": {
            "loader": "autopilot_cases",
            "params": {"file": str(cases_file.resolve())},
        },
        "scorers": [
            {
                "name": "autopilot_scorer",
                "params": {
                    "contract": str(contract_path.resolve()) if contract_path else "",
                    "hive_path": str(Path(hive_path).resolve()) if hive_path else "",
                },
            }
        ],
        "repetitions": 1,
        "model_identity": "warn",
    }
    eval_path = folder / "eval.yaml"
    eval_path.write_text(yaml.safe_dump(eval_doc, sort_keys=False), encoding="utf-8")
    return eval_path


def init_autopilot_program(
    harness_dir: str | Path,
    program_name: str,
    *,
    budget_usd: float,
    rounds: int,
    director_model: str | None = None,
    hive_path: str | Path | None = None,
) -> Program:
    """Create a research Program wired to the harness's living working + regression splits."""
    base = harness_path(harness_dir).parent
    trust.ensure_trusted(base, lambda _p: True)
    spec = load_spec(base)
    dataset = LivingDataset(base)
    working = dataset.working()
    regression = dataset.regression()

    if len(working) < 2:
        raise SpecError(
            f"autopilot needs at least 2 working cases in {dataset.working_path} "
            f"(currently {len(working)})"
        )

    auto = spec.evolution.autopilot
    levers = [
        lever
        for lever in SCAFFOLDING_LEVERS
        if any(lever == m or lever.startswith(m + ".") for m in spec.evolution.mutable)
        and not any(lever == f or lever.startswith(f + ".") for f in spec.evolution.frozen)
    ]
    if not levers:
        levers = ["system_prompt"] if "system_prompt" in spec.evolution.mutable else []
    if not levers:
        raise SpecError("no mutable scaffolding levers available for autopilot")

    execution_block = _auto_execution_policy(spec, base, dataset.replay_path)
    holdout_ratio = (
        round(len(regression) / max(1, len(working) + len(regression)), 3)
        if regression
        else 0.0
    )
    holdout_ratio = min(0.8, max(0.0, holdout_ratio))

    charter = Charter.model_validate(
        {
            "goal": (spec.description or f"Improve {spec.name}").strip(),
            "eval": AUTOPILOT_EVAL_REL,
            "holdout": holdout_ratio,
            "levers": levers,
            "budget": {
                "usd": float(budget_usd),
                "rounds": int(rounds),
                "split": (
                    {"exploration": 0.25, "experiments": 0.60, "confirmation": 0.15}
                    if regression
                    else {"exploration": 0.30, "experiments": 0.70, "confirmation": 0.0}
                ),
            },
            "stop": {"no_progress_rounds": max(1, min(2, int(rounds)))},
            "execution": execution_block,
            "models": {
                "director": director_selector(director_model or auto.director_model)
            },
            "experiments_per_round": 2,
        }
    )

    policy = resolve(spec, charter.execution)
    if policy.errors:
        raise SpecError("autopilot execution policy error: " + "; ".join(policy.errors))

    root = program_root(base, program_name)
    if root.exists():
        raise SpecError(f"autopilot program '{program_name}' already exists")
    root.mkdir(parents=True)

    cases_file = root / "living_cases.jsonl"
    all_rows = [
        {
            "id": c.id,
            "input": c.input,
            "expected": c.expected,
            "metadata": {"provenance": c.provenance, "split": "working"},
        }
        for c in working
    ] + [
        {
            "id": c.id,
            "input": c.input,
            "expected": c.expected,
            "metadata": {"provenance": c.provenance, "split": "regression"},
        }
        for c in regression
    ]
    cases_file.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in all_rows),
        encoding="utf-8",
    )

    contract_copy: Path | None = None
    if dataset.contract_path.is_file():
        contract_copy = root / "contract.yaml"
        shutil.copy2(dataset.contract_path, contract_copy)

    (root / "research.yaml").write_text(
        yaml.safe_dump(charter.model_dump(mode="json", exclude_none=True), sort_keys=False),
        encoding="utf-8",
    )
    program = Program(base, program_name)
    c0 = program.copy_candidate(base, "c0")
    construct.set_value(c0, "id", program_key(spec.identity, program_name))
    _write_candidate_eval(c0, cases_file, contract_copy, hive_path)

    if dataset.replay_path.is_file():
        shutil.copy2(dataset.replay_path, program.replay.path)

    now = datetime.now(UTC).isoformat()
    working_ids = [c.id for c in working]
    holdout_ids = [c.id for c in regression]
    program.ledger.append(
        "program_started",
        name=program_name,
        mode="autopilot",
        base_version=spec_version_hash(spec, base),
        base_identity=spec.identity,
        program_identity=load_spec(c0).identity,
        working=len(working_ids),
        holdout=len(holdout_ids),
        policy={"tools": policy.tools, "mcp": policy.mcp},
        charter=charter.model_dump(mode="json", exclude_none=True),
    )
    program.save_state(
        {
            "name": program_name,
            "status": "active",
            "unit": "baseline",
            "round": 0,
            "started_at": now,
            "incumbent": "c0",
            "candidates": {
                "c0": {
                    "parent": None,
                    "changes": [],
                    "hypothesis": None,
                    "version": program.version_of("c0"),
                }
            },
            "split": {"working": working_ids, "holdout": holdout_ids},
            "hypotheses": [],
            "experiments": [],
            "pending_experiments": [],
            "findings": [],
            "calibration": [],
            "rounds_without_progress": 0,
            "cost_model": None,
            "stop_reason": None,
            "confirmation": None,
            "promotion": None,
        }
    )
    return program
