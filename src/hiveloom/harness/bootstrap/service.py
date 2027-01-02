"""Agentic bootstrap service: creates a v0 self-improving harness + living dataset.

Instead of emitting one static JSON plan and stopping, ``bootstrap_harness``
runs the confined ``bootstrap-builder`` harness with typed construction and
dataset-seeding tools:

1. ``inspect_brief`` / ``read_sample_file`` — inspect the loose task, optional
   seed files or examples, and the live builtin catalog.
2. ``configure_harness`` — build ``harness.yaml`` via ``construct.*`` with full
   scaffolding mutability, relevant memory selection, and ``evolution.autopilot``.
3. ``write_confined_tool`` / ``write_skill`` — author working, OS-confined
   deterministic Python helpers under ``tools/confined/*.py`` (stubs refused)
   and domain skills under ``skills/<slug>/SKILL.md``.
4. ``seed_living_dataset`` — establish deterministic ``contract.yaml`` criteria
   and populate ``working.jsonl`` + sealed ``regression.jsonl``.
5. ``verify_bootstrap`` — validate the spec, run ``dry_run``, and (when
   ``smoke=True`` or an ``executor_provider`` is supplied) execute seed cases
   and report verifier/contract feedback so the builder repairs defects before
   returning.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import yaml

from hiveloom.errors import HiveloomError, SpecError
from hiveloom.evolve.autopilot.dataset import LivingDataset
from hiveloom.evolve.research.contract import Contract, applies, check_deterministic
from hiveloom.evolve.research.service import director_selector
from hiveloom.harness import construct
from hiveloom.harness.catalog import CATALOGS
from hiveloom.logging.trace import spec_version_hash
from hiveloom.runtime import runner
from hiveloom.runtime.safety import trust
from hiveloom.spec.loader import (
    HARNESS_FILENAME,
    atomic_write_text,
    load_spec,
    validate_harness,
)
from hiveloom.spec.schema import SCAFFOLDING_MUTABLE, AutopilotMode

BUILDER_DIR = Path(__file__).parent / "builder"
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_CONFINED_FILE_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}\.py$")
_FUNC_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")
_STUB_PATTERNS = (
    re.compile(r"\bNotImplementedError\b"),
    re.compile(r"#\s*TODO\b", re.IGNORECASE),
    re.compile(r'"""\s*TODO\b', re.IGNORECASE),
)
_MAX_SAMPLE_BYTES = 32_768


class BootstrapError(HiveloomError):
    """Raised when ``bootstrap_harness`` fails to produce a valid self-improving harness."""


def _catalog_summary() -> dict[str, list[dict[str, Any]]]:
    from hiveloom import ext

    ext.ensure_environment_loaded()
    out: dict[str, list[dict[str, Any]]] = {}
    for kind in ("tools", "validators", "guardrails", "policies"):
        items: list[dict[str, Any]] = []
        for entry in CATALOGS[kind].values():
            items.append(
                {
                    "name": entry.name,
                    "description": entry.description,
                    "params": [
                        {
                            "name": p.name,
                            "type": p.type,
                            "required": p.required,
                            "default": p.default,
                        }
                        for p in entry.params
                    ],
                }
            )
        out[kind] = items
    return out


def _load_seed_items(seeds_path: Path | None) -> list[dict[str, Any]]:
    if seeds_path is None:
        return []
    if seeds_path.is_dir():
        items: list[dict[str, Any]] = []
        for child in sorted(seeds_path.iterdir()):
            if child.is_file() and not child.name.startswith("."):
                items.append(
                    {
                        "file": child.name,
                        "preview": child.read_text(encoding="utf-8", errors="replace")[:1000],
                    }
                )
        return items[:20]
    text = seeds_path.read_text(encoding="utf-8")
    if seeds_path.suffix.lower() == ".jsonl":
        rows: list[dict[str, Any]] = []
        for line in text.splitlines():
            if line.strip():
                obj = json.loads(line)
                rows.append(obj if isinstance(obj, dict) else {"input": str(obj)})
        return rows[:50]
    if seeds_path.suffix.lower() in (".yaml", ".yml"):
        loaded = yaml.safe_load(text)
        if isinstance(loaded, list):
            return [x if isinstance(x, dict) else {"input": str(x)} for x in loaded[:50]]
        if isinstance(loaded, dict):
            return [loaded]
    if seeds_path.suffix.lower() == ".json":
        loaded = json.loads(text)
        if isinstance(loaded, list):
            return [x if isinstance(x, dict) else {"input": str(x)} for x in loaded[:50]]
        if isinstance(loaded, dict):
            return [loaded]
    return [{"file": seeds_path.name, "input": text[:4000]}]


class BootstrapSession:
    """In-memory tool session bound to one target harness folder during bootstrap."""

    def __init__(
        self,
        *,
        task_description: str,
        target_dir: Path,
        autopilot_config: dict[str, Any],
        executor_model: str | None = None,
        executor_provider: Any | None = None,
        seeds_path: Path | None = None,
        examples: list[str] | None = None,
        smoke: bool = False,
    ) -> None:
        self.task_description = task_description.strip()
        self.target_dir = target_dir
        self.autopilot_config = dict(autopilot_config)
        self.executor_model = executor_model
        self.executor_provider = executor_provider
        self.seeds_path = seeds_path.resolve() if seeds_path is not None else None
        self.examples = [e.strip() for e in (examples or []) if e and e.strip()]
        self.smoke = smoke
        self.calls: list[str] = []
        self.last_verification: dict[str, Any] | None = None
        self._tool_modes: dict[str, str] = dict(autopilot_config.get("tool_modes") or {})

    def task_prompt(self) -> str:
        lines = [
            "Bootstrap a self-improving hiveloom harness for the following task:",
            "",
            self.task_description,
            "",
            "Required workflow:",
            "1. Call inspect_brief() to inspect the task, examples/seeds, and builtin catalog.",
            "2. Call configure_harness(...) with a clear focused system_prompt, validators "
            "(prefer output_schema or deterministic builtin validators when appropriate), "
            "and loop settings.",
            "3. When deterministic parsing, normalization, validation, or calculation helps, "
            "author a real working helper via write_confined_tool(...) (never stubs).",
            "4. Call seed_living_dataset(...) with deterministic contract criteria (when "
            "applicable), at least 2 realistic working_cases (including tricky edge cases), "
            "and at least 1 distinct regression_cases holdout item.",
            "5. Call verify_bootstrap() and repair any validation, dry-run, or smoke-test "
            "failures before finishing.",
        ]
        return "\n".join(lines)

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(name)
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"refused": f"unknown bootstrap tool {name!r}"}
        try:
            return handler(**arguments)
        except (HiveloomError, ValueError, KeyError, TypeError, OSError) as exc:
            return {"refused": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------------ #
    # Tool implementations
    # ------------------------------------------------------------------ #
    def _tool_inspect_brief(self) -> dict[str, Any]:
        return {
            "task": self.task_description,
            "target_dir": self.target_dir.name,
            "executor_model": self.executor_model or "default",
            "autopilot": self.autopilot_config,
            "examples": self.examples,
            "seeds": _load_seed_items(self.seeds_path),
            "smoke_enabled": bool(self.smoke or self.executor_provider is not None),
            "catalog": _catalog_summary(),
        }

    def _tool_read_sample_file(self, *, path: str) -> dict[str, Any]:
        if self.seeds_path is None:
            return {"refused": "no seeds path was provided for this bootstrap session"}
        root = self.seeds_path if self.seeds_path.is_dir() else self.seeds_path.parent
        candidate = (root / path).resolve()
        if candidate != root and root not in candidate.parents:
            return {"refused": f"path {path!r} escapes the permitted sample root"}
        if not candidate.is_file():
            return {"refused": f"sample file {path!r} does not exist"}
        content = candidate.read_text(encoding="utf-8", errors="replace")
        truncated = len(content.encode("utf-8")) > _MAX_SAMPLE_BYTES
        return {
            "path": path,
            "content": content[:_MAX_SAMPLE_BYTES],
            "truncated": truncated,
        }

    def _apply_executor_model(self) -> None:
        if not self.executor_model:
            return
        if "/" in self.executor_model:
            prov, _, mid = self.executor_model.partition("/")
            construct.set_value(self.target_dir, "model.provider", prov)
            construct.set_value(self.target_dir, "model.id", mid)
        else:
            construct.set_value(self.target_dir, "model.id", self.executor_model)

    def _sync_autopilot_config(self) -> None:
        cfg = dict(self.autopilot_config)
        if self._tool_modes:
            merged = dict(cfg.get("tool_modes") or {})
            merged.update(self._tool_modes)
            cfg["tool_modes"] = merged
        construct.set_value(self.target_dir, "evolution.autopilot", cfg)

    def _tool_configure_harness(
        self,
        *,
        name: str,
        description: str,
        system_prompt: str,
        builtin_tools: list[dict[str, Any]],
        validators: list[dict[str, Any]],
        output_schema: dict[str, Any] | None,
        loop_policy: str,
        loop_steps: list[Any],
        max_turns: int,
        enable_propose_memory: bool,
    ) -> dict[str, Any]:
        slug = re.sub(r"[^a-z0-9-]+", "-", name.strip().lower()).strip("-") or "bootstrapped-task"
        if not (self.target_dir / HARNESS_FILENAME).exists():
            construct.init_harness(
                self.target_dir, slug, description.strip() or self.task_description
            )
            trust.record_trust(self.target_dir)
        else:
            trust.record_trust(self.target_dir)
            construct.set_value(self.target_dir, "name", slug)
            construct.set_value(
                self.target_dir,
                "description",
                description.strip() or self.task_description,
            )

        self._apply_executor_model()
        construct.set_value(self.target_dir, "system_prompt", system_prompt)
        construct.set_value(self.target_dir, "loop.max_turns", int(max_turns))
        construct.set_value(self.target_dir, "loop.policy", loop_policy)
        if loop_steps:
            construct.set_value(self.target_dir, "loop.steps", loop_steps)

        # Preserve any already-authored confined code tools while updating builtins.
        existing = load_spec(self.target_dir)
        existing_builtins = {
            t.builtin for t in existing.tools if getattr(t, "builtin", None) is not None
        }
        wanted_tools = list(builtin_tools or [])
        if enable_propose_memory and not any(
            t.get("builtin") == "propose_memory" for t in wanted_tools if isinstance(t, dict)
        ):
            wanted_tools.append({"builtin": "propose_memory"})

        for entry in wanted_tools:
            if not isinstance(entry, dict) or not entry.get("builtin"):
                return {"refused": f"each builtin_tools item must name 'builtin', got {entry!r}"}
            bname = str(entry["builtin"])
            if bname in existing_builtins:
                continue
            cat = CATALOGS["tools"].get(bname)
            if cat is None:
                return {"refused": f"unknown builtin tool {bname!r}"}
            params = {p.name: entry[p.name] for p in cat.params if p.name in entry}
            construct.add_tool(
                self.target_dir,
                builtin=bname,
                description=entry.get("description"),
                **params,
            )
            existing_builtins.add(bname)

        if output_schema is not None:
            if not isinstance(output_schema, dict):
                return {"refused": "output_schema must be a JSON Schema object"}
            schema_file = self.target_dir / "schemas" / "output.json"
            schema_file.parent.mkdir(parents=True, exist_ok=True)
            schema_body = dict(output_schema)
            schema_body.setdefault("$schema", "https://json-schema.org/draft/2020-12/schema")
            schema_body.setdefault("type", "object")
            atomic_write_text(schema_file, json.dumps(schema_body, indent=2) + "\n")

        # Configure validators cleanly: reset to requested list (defaulting to output_schema
        # when provided, plus not_empty).
        wanted_validators = list(validators or [])
        if output_schema is not None and not any(
            isinstance(v, dict) and v.get("builtin") == "output_schema"
            for v in wanted_validators
        ):
            wanted_validators.append(
                {"builtin": "output_schema", "schema_file": "./schemas/output.json"}
            )
        if not wanted_validators:
            wanted_validators.append({"builtin": "not_empty"})

        construct.set_value(self.target_dir, "verify.validators", [])
        for v_entry in wanted_validators:
            if not isinstance(v_entry, dict) or not v_entry.get("builtin"):
                return {"refused": f"each validators item must name 'builtin', got {v_entry!r}"}
            vname = str(v_entry["builtin"])
            cat = CATALOGS["validators"].get(vname)
            if cat is None:
                return {"refused": f"unknown builtin validator {vname!r}"}
            if vname == "output_schema":
                rel_schema = str(v_entry.get("schema_file", "./schemas/output.json"))
                s_path = (self.target_dir / rel_schema).resolve()
                if not s_path.is_file():
                    return {
                        "refused": (
                            f"output_schema references {rel_schema!r}, which does not exist; "
                            "pass output_schema={...} to configure_harness"
                        )
                    }
            params = {p.name: v_entry[p.name] for p in cat.params if p.name in v_entry}
            construct.add_validator(
                self.target_dir,
                builtin=vname,
                description=v_entry.get("description"),
                **params,
            )

        # Self-improving posture: full scaffolding mutable, relevance-selected memory,
        # trace excerpts enabled, and autopilot configured.
        construct.set_value(self.target_dir, "evolution.enabled", True)
        construct.set_value(self.target_dir, "evolution.mutable", list(SCAFFOLDING_MUTABLE))
        construct.set_value(self.target_dir, "evolution.trace_excerpts.enabled", True)
        construct.set_value(self.target_dir, "memory.selection", "relevant")
        self._sync_autopilot_config()

        spec = load_spec(self.target_dir)
        return {
            "configured": True,
            "name": spec.name,
            "version_hash": spec_version_hash(spec, self.target_dir),
            "tools": [
                getattr(t, "builtin", None) or getattr(t, "code", "")
                for t in spec.tools
            ],
            "validators": [
                getattr(v, "builtin", None) or getattr(v, "code", "")
                for v in spec.verify.validators
            ],
        }

    def _tool_write_confined_tool(
        self,
        *,
        filename: str,
        function_name: str,
        description: str,
        source: str,
        allow_in_autopilot: bool = True,
    ) -> dict[str, Any]:
        if not (self.target_dir / HARNESS_FILENAME).exists():
            return {"refused": "call configure_harness(...) before write_confined_tool(...)"}
        clean_file = filename.strip()
        if clean_file.startswith("tools/confined/"):
            clean_file = clean_file[len("tools/confined/") :]
        if not clean_file.endswith(".py"):
            clean_file += ".py"
        if not _CONFINED_FILE_RE.match(clean_file):
            return {
                "refused": (
                    f"filename {filename!r} must be a simple Python module name "
                    "under tools/confined/ (e.g. 'normalize.py')"
                )
            }
        if not _FUNC_RE.match(function_name):
            return {"refused": f"invalid function_name {function_name!r}"}
        for pattern in _STUB_PATTERNS:
            if pattern.search(source):
                return {
                    "refused": (
                        "confined helper tools must be complete working implementations; "
                        "stub markers (NotImplementedError / TODO) are refused"
                    )
                }

        rel_code = f"tools/confined/{clean_file}:{function_name}"
        file_path = self.target_dir / "tools" / "confined" / clean_file
        previous = file_path.read_text(encoding="utf-8") if file_path.is_file() else None
        file_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(file_path, source.rstrip() + "\n")

        try:
            spec = load_spec(self.target_dir)
            already = any(getattr(t, "code", None) == rel_code for t in spec.tools)
            if already:
                validate_harness(self.target_dir)
            else:
                construct.add_tool(
                    self.target_dir,
                    code=rel_code,
                    description=description.strip() or f"Confined helper {function_name}",
                    confined=True,
                )
            if allow_in_autopilot:
                self._tool_modes[function_name] = "allow"
                self._sync_autopilot_config()
        except Exception as exc:  # noqa: BLE001 - restore file on validation failure
            if previous is None:
                file_path.unlink(missing_ok=True)
            else:
                atomic_write_text(file_path, previous)
            return {"refused": f"confined tool validation failed: {exc}"}

        return {
            "written": True,
            "code_ref": rel_code,
            "function_name": function_name,
            "confined": True,
        }

    def _tool_write_skill(
        self,
        *,
        slug: str,
        description: str,
        body: str,
    ) -> dict[str, Any]:
        if not (self.target_dir / HARNESS_FILENAME).exists():
            return {"refused": "call configure_harness(...) before write_skill(...)"}
        clean_slug = slug.strip().lower()
        if not _SLUG_RE.match(clean_slug):
            return {"refused": f"skill slug {slug!r} must match [a-z0-9][a-z0-9_-]*"}
        if not description.strip() or not body.strip():
            return {"refused": "skill description and body must be non-empty"}

        skill_file = self.target_dir / "skills" / clean_slug / "SKILL.md"
        previous = skill_file.read_text(encoding="utf-8") if skill_file.is_file() else None
        frontmatter = yaml.safe_dump(
            {"name": clean_slug, "description": description.strip()},
            sort_keys=False,
            allow_unicode=True,
            width=10_000,
        ).strip()
        doc = f"---\n{frontmatter}\n---\n\n{body.strip()}\n"
        skill_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(skill_file, doc)
        try:
            spec = load_spec(self.target_dir)
            has_file_read = any(
                getattr(t, "builtin", None) == "file_read" for t in spec.tools
            )
            if not has_file_read:
                construct.add_tool(self.target_dir, builtin="file_read")
                spec = load_spec(self.target_dir)
            skills = list(spec.skills)
            if clean_slug not in skills:
                skills.append(clean_slug)
                construct.set_value(self.target_dir, "skills", skills)
            else:
                validate_harness(self.target_dir)
        except Exception as exc:  # noqa: BLE001
            if previous is None:
                shutil.rmtree(skill_file.parent, ignore_errors=True)
            else:
                atomic_write_text(skill_file, previous)
            return {"refused": f"skill validation failed: {exc}"}
        return {"written": True, "skill": clean_slug}

    def _tool_seed_living_dataset(
        self,
        *,
        working_cases: list[dict[str, Any]],
        regression_cases: list[dict[str, Any]],
        criteria: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not (self.target_dir / HARNESS_FILENAME).exists():
            return {"refused": "call configure_harness(...) before seed_living_dataset(...)"}
        if len(working_cases) < 2:
            return {"refused": "provide at least 2 working_cases"}
        if len(regression_cases) < 1:
            return {"refused": "provide at least 1 regression_cases holdout case"}

        spec = load_spec(self.target_dir)
        dataset = LivingDataset(self.target_dir)

        validated_contract: Contract | None = None
        if criteria:
            for item in criteria:
                kind = ((item.get("check") or {}) if isinstance(item, dict) else {}).get("kind")
                if kind == "judge":
                    return {
                        "refused": (
                            "bootstrap autopilot contracts use deterministic checks only "
                            "(contains, not_contains, exact, regex, json_field, json_present)"
                        )
                    }
            validated_contract = Contract.model_validate({"criteria": criteria})

        # Stage into clean split lists so repeated calls replace bad drafts cleanly.
        if dataset.working_path.is_file():
            dataset.working_path.unlink()
        if dataset.regression_path.is_file():
            dataset.regression_path.unlink()
        if validated_contract is not None:
            dataset.save_contract(validated_contract)
        elif dataset.contract_path.is_file():
            dataset.contract_path.unlink()

        added_reg: list[str] = []
        skipped: list[dict[str, str]] = []
        for idx, raw_case in enumerate(regression_cases, start=1):
            inp = str(raw_case.get("input") or "").strip()
            if not inp:
                return {"refused": f"regression_cases[{idx - 1}] has empty input"}
            case, action = dataset.add_regression_case(
                spec,
                input_text=inp,
                provenance="seed",
                expected=dict(raw_case.get("expected") or {}),
                notes=str(raw_case.get("notes") or ""),
                case_id=raw_case.get("id"),
            )
            if case is not None:
                added_reg.append(case.id)
            else:
                skipped.append({"split": "regression", "index": str(idx - 1), "reason": action})

        added_work: list[str] = []
        for idx, raw_case in enumerate(working_cases, start=1):
            inp = str(raw_case.get("input") or "").strip()
            if not inp:
                return {"refused": f"working_cases[{idx - 1}] has empty input"}
            case, action = dataset.add_working_case(
                spec,
                input_text=inp,
                provenance="seed",
                expected=dict(raw_case.get("expected") or {}),
                notes=str(raw_case.get("notes") or ""),
                case_id=raw_case.get("id"),
            )
            if case is not None:
                added_work.append(case.id)
            else:
                skipped.append({"split": "working", "index": str(idx - 1), "reason": action})

        if len(dataset.working()) < 2 or len(dataset.regression()) < 1:
            return {
                "refused": (
                    "after deduplication and holdout-leakage filtering, dataset needs >= 2 "
                    f"working cases and >= 1 regression case (got {len(dataset.working())} "
                    f"working, {len(dataset.regression())} regression; skipped={skipped})"
                )
            }

        return {
            "seeded": True,
            "criteria": [c.id for c in validated_contract.criteria] if validated_contract else [],
            "working_cases": len(dataset.working()),
            "regression_cases": len(dataset.regression()),
            "skipped": skipped,
        }

    def _tool_verify_bootstrap(self, *, run_smoke: bool = False) -> dict[str, Any]:
        if not (self.target_dir / HARNESS_FILENAME).exists():
            return {"ok": False, "reason": "harness.yaml has not been created yet"}

        spec = validate_harness(self.target_dir)
        dataset = LivingDataset(self.target_dir)
        working = dataset.working()
        regression = dataset.regression()
        if len(working) < 2 or len(regression) < 1:
            result = {
                "ok": False,
                "reason": (
                    "living dataset is incomplete: call seed_living_dataset with >= 2 "
                    f"working_cases and >= 1 regression_cases (have {len(working)} and "
                    f"{len(regression)})"
                ),
            }
            self.last_verification = result
            return result

        sample_input = working[0].input
        dry = runner.dry_run(
            self.target_dir,
            sample_input,
            literal_input=True,
            approve_trust=lambda _p: True,
        )

        smoke_results: list[dict[str, Any]] = []
        should_smoke = bool(self.smoke or run_smoke) and (
            self.smoke or self.executor_provider is not None
        )
        if should_smoke:
            contract = dataset.load_contract()
            smoke_trace_dir = self.target_dir / ".hiveloom" / "bootstrap" / "smoke_traces"
            for case in working[:2]:
                run_res = runner.run_harness(
                    self.target_dir,
                    case.input,
                    literal_input=True,
                    provider=self.executor_provider,
                    ingest=False,
                    trace_dir=smoke_trace_dir,
                    approve_trust=lambda _p: True,
                )
                failed_criteria: list[str] = []
                if run_res.status == "success" and contract is not None:
                    for crit in contract.criteria:
                        if crit.check.deterministic and applies(crit, case.expected):
                            ok_crit = check_deterministic(
                                crit, run_res.output or "", case.expected
                            )
                            if ok_crit is False:
                                failed_criteria.append(crit.id)
                smoke_results.append(
                    {
                        "case_id": case.id,
                        "status": run_res.status,
                        "passed": run_res.status == "success" and not failed_criteria,
                        "failed_criteria": failed_criteria,
                        "output_preview": (run_res.output or "")[:300],
                    }
                )

        smoke_ok = all(item["passed"] for item in smoke_results) if smoke_results else True
        result = {
            "ok": smoke_ok,
            "name": spec.name,
            "version_hash": spec_version_hash(spec, self.target_dir),
            "dry_run_ok": True,
            "active_tools": dry.get("tools", []),
            "working_cases": len(working),
            "regression_cases": len(regression),
            "smoke_ran": bool(smoke_results),
            "smoke_results": smoke_results,
        }
        self.last_verification = result
        return result


def bootstrap_harness(
    task_description: str,
    output_dir: str | Path,
    *,
    builder_model: str | None = None,
    builder_provider: Any | None = None,
    executor_model: str | None = None,
    executor_provider: Any | None = None,
    seeds_path: str | Path | None = None,
    examples: list[str] | None = None,
    autopilot_mode: AutopilotMode = "auto_confirmed",
    max_total_usd: float = 10.0,
    max_usd_per_cycle: float = 1.0,
    min_failures: int = 2,
    min_runs: int = 8,
    min_friction_events: int = 4,
    cooldown_minutes: float = 15.0,
    smoke: bool = False,
    builder_cost_cap_usd: float = 2.0,
) -> dict[str, Any]:
    """Build a self-improving harness + living seed dataset from a loose task.

    Runs the packaged ``bootstrap-builder`` agent harness against a fresh
    ``output_dir``, verifies the resulting spec + ``dry_run`` + living dataset
    splits, and removes partial output if bootstrapping fails.
    """
    if not task_description or not task_description.strip():
        raise SpecError("task_description must not be empty")
    target = Path(output_dir).resolve()
    if (target / HARNESS_FILENAME).exists():
        raise SpecError(f"a harness already exists at {target / HARNESS_FILENAME}")

    resolved_seeds: Path | None = None
    if seeds_path is not None:
        resolved_seeds = Path(seeds_path).resolve()
        if not resolved_seeds.exists():
            raise SpecError(f"seeds path does not exist: {seeds_path}")

    selector = director_selector(builder_model)
    provider_name, _, model_id = selector.partition("/")

    autopilot_cfg: dict[str, Any] = {
        "enabled": True,
        "mode": autopilot_mode,
        "min_runs": int(min_runs),
        "min_failures": int(min_failures),
        "min_friction_events": int(min_friction_events),
        "cooldown_minutes": float(cooldown_minutes),
        "max_usd_per_cycle": float(max_usd_per_cycle),
        "max_total_usd": float(max_total_usd),
        "auto_rollback": True,
    }
    if builder_model:
        autopilot_cfg["director_model"] = selector

    target_existed = target.exists()
    target.mkdir(parents=True, exist_ok=True)
    session = BootstrapSession(
        task_description=task_description,
        target_dir=target,
        autopilot_config=autopilot_cfg,
        executor_model=executor_model,
        executor_provider=executor_provider,
        seeds_path=resolved_seeds,
        examples=examples,
        smoke=smoke,
    )

    try:
        builder_trace_dir = target / ".hiveloom" / "bootstrap" / "traces"
        builder_run = runner.run_harness(
            BUILDER_DIR,
            session.task_prompt(),
            literal_input=True,
            context={"bootstrap": session},
            provider=builder_provider,
            model_override=None if builder_provider is not None else model_id,
            provider_override=None if builder_provider is not None else provider_name,
            trace_dir=builder_trace_dir,
            ingest=False,
            approve_trust=lambda _p: True,
            cost_cap_usd=builder_cost_cap_usd,
        )
        if not (target / HARNESS_FILENAME).exists():
            raise BootstrapError(
                f"bootstrap builder finished ({builder_run.status}) without creating harness.yaml"
            )

        # Enforce final autopilot settings & Run verification gate even if the builder
        # forgot to call verify_bootstrap as its last tool call.
        session._sync_autopilot_config()
        verification = session._tool_verify_bootstrap(run_smoke=smoke)
        if not verification.get("dry_run_ok", False):
            raise BootstrapError(
                f"bootstrapped harness failed verification: {verification.get('reason')}"
            )
        dataset = LivingDataset(target)
        if len(dataset.working()) < 2 or len(dataset.regression()) < 1:
            raise BootstrapError(
                "bootstrapped harness did not seed a valid living dataset "
                f"(working={len(dataset.working())}, regression={len(dataset.regression())})"
            )
        spec = validate_harness(target)
        trust.record_trust(target)
        return {
            "ok": True,
            "name": spec.name,
            "directory": str(target),
            "version_hash": spec_version_hash(spec, target),
            "builder_run_id": builder_run.run_id,
            "builder_status": builder_run.status,
            "builder_cost_usd": round(float(builder_run.cost_usd or 0.0), 6),
            "autopilot": spec.evolution.autopilot.model_dump(mode="json", exclude_none=True),
            "dataset": dataset.summary(),
            "dry_run_ok": True,
            "smoke_ran": verification.get("smoke_ran", False),
            "smoke_results": verification.get("smoke_results", []),
        }
    except Exception:
        if not target_existed and target.exists():
            shutil.rmtree(target, ignore_errors=True)
        raise
