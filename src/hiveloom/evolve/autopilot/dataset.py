"""Living working + sealed regression dataset for self-improving harnesses.

Located under ``<harness>/.hiveloom/autopilot/``:
* ``contract.yaml``            — optional deterministic acceptance criteria
* ``dataset/working.jsonl``    — active failures, high-friction runs, and seeds
* ``dataset/regression.jsonl`` — sealed holdout (confirmed outcomes & graduated fixes)
* ``replay.jsonl``             — durable redacted tool-call recordings

All stored text passes through ``logging.redact`` plus ``egress`` credential
patterns before persistence. Working cases that duplicate or lexically copy
(tf-idf similarity >= 0.8) a regression holdout case are refused unless an
explicit ``outcome_failure`` moves a mislabeled regression case back to work.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from hiveloom.evolve.research.contract import Contract
from hiveloom.evolve.research.dataset import NEAR_DUPLICATE, normalize_input, similarity
from hiveloom.logging.trace import TraceRedactor
from hiveloom.runtime.safety.egress import CREDENTIAL_PATTERNS, REDACTION
from hiveloom.spec.loader import atomic_write_text, harness_path
from hiveloom.spec.schema import HarnessSpec

CaseProvenance = Literal[
    "seed",
    "harvest_failure",
    "harvest_friction",
    "outcome_failure",
    "outcome_success",
    "graduated",
]

_PROTECTED_PROVENANCE = frozenset({"seed", "outcome_failure", "outcome_success"})


def autopilot_root(harness_dir: str | Path) -> Path:
    base = harness_path(harness_dir).parent
    return base / ".hiveloom" / "autopilot"


def scrub_for_autopilot(spec: HarnessSpec, value: Any) -> Any:
    """Apply ``logging.redact``, ``egress.patterns``, and credential scrubbing."""
    patterns = [*spec.logging.redact.patterns, *spec.egress.patterns]
    if spec.egress.detect_credentials:
        patterns.extend(pat for _name, pat in CREDENTIAL_PATTERNS)
    redactor = TraceRedactor(
        patterns=patterns,
        keys=spec.logging.redact.keys,
        paths=spec.logging.redact.paths,
    )
    scrubbed = redactor.redact(value)
    if isinstance(scrubbed, str) and spec.egress.detect_credentials:
        for _name, pat in CREDENTIAL_PATTERNS:
            scrubbed = re.sub(pat, REDACTION, scrubbed)
    return scrubbed


def _input_digest(text: str) -> str:
    return hashlib.sha256(normalize_input(text).encode("utf-8")).hexdigest()[:12]


class LivingCase(BaseModel):
    """One case in the harness's living working or sealed regression split."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=120)
    input: str = Field(min_length=1, max_length=16_000)
    expected: dict[str, Any] = Field(default_factory=dict)
    provenance: CaseProvenance
    source_run_id: str | None = None
    failure_signature: str = ""
    notes: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class LivingDataset:
    """Manages ``working.jsonl``, sealed ``regression.jsonl``, and ``contract.yaml``."""

    def __init__(self, harness_dir: str | Path) -> None:
        self.base = harness_path(harness_dir).parent
        self.root = autopilot_root(self.base)
        self.working_path = self.root / "dataset" / "working.jsonl"
        self.regression_path = self.root / "dataset" / "regression.jsonl"
        self.contract_path = self.root / "contract.yaml"
        self.replay_path = self.root / "replay.jsonl"

    def exists(self) -> bool:
        return (
            self.working_path.is_file()
            or self.regression_path.is_file()
            or self.contract_path.is_file()
        )

    @staticmethod
    def _read_cases(path: Path) -> list[LivingCase]:
        if not path.is_file():
            return []
        cases: list[LivingCase] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                cases.append(LivingCase.model_validate_json(line))
        return cases

    @staticmethod
    def _write_cases(path: Path, cases: list[LivingCase]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "".join(c.model_dump_json() + "\n" for c in cases)
        atomic_write_text(path, body)

    def working(self) -> list[LivingCase]:
        return self._read_cases(self.working_path)

    def regression(self) -> list[LivingCase]:
        return self._read_cases(self.regression_path)

    def load_contract(self) -> Contract | None:
        if not self.contract_path.is_file():
            return None
        raw = yaml.safe_load(self.contract_path.read_text(encoding="utf-8")) or {}
        if not raw.get("criteria"):
            return None
        return Contract.model_validate(raw)

    def save_contract(self, contract: Contract | dict[str, Any]) -> Contract:
        validated = (
            contract
            if isinstance(contract, Contract)
            else Contract.model_validate(contract)
        )
        self.contract_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self.contract_path,
            yaml.safe_dump(validated.model_dump(mode="json", exclude_none=True), sort_keys=False),
        )
        return validated

    @staticmethod
    def _rotate_to_cap(cases: list[LivingCase], cap: int) -> list[LivingCase]:
        """Evict oldest auto-harvested cases first when full, preserving seeds & outcomes."""
        if len(cases) <= cap:
            return cases
        excess = len(cases) - cap
        evict_indices: list[int] = []
        for idx, case in enumerate(cases):
            if case.provenance not in _PROTECTED_PROVENANCE:
                evict_indices.append(idx)
                if len(evict_indices) >= excess:
                    break
        if len(evict_indices) < excess:
            for idx in range(len(cases)):
                if idx not in evict_indices:
                    evict_indices.append(idx)
                    if len(evict_indices) >= excess:
                        break
        drop = set(evict_indices)
        return [c for idx, c in enumerate(cases) if idx not in drop]

    def add_working_case(
        self,
        spec: HarnessSpec,
        *,
        input_text: str,
        provenance: CaseProvenance,
        expected: dict[str, Any] | None = None,
        source_run_id: str | None = None,
        failure_signature: str = "",
        notes: str = "",
        case_id: str | None = None,
    ) -> tuple[LivingCase | None, str]:
        """Insert a scrubbed case into ``working.jsonl``, respecting holdout isolation."""
        clean_input = str(scrub_for_autopilot(spec, input_text)).strip()[:16_000]
        if not clean_input:
            return None, "empty_input"
        clean_expected = dict(scrub_for_autopilot(spec, expected or {}))
        clean_notes = str(scrub_for_autopilot(spec, notes))[:500]
        clean_sig = str(scrub_for_autopilot(spec, failure_signature))[:160]
        norm = normalize_input(clean_input)

        regression = self.regression()
        if provenance == "outcome_failure":
            # Explicit human failure label overrides any prior regression assumption.
            kept_reg = [c for c in regression if normalize_input(c.input) != norm]
            if len(kept_reg) != len(regression):
                self._write_cases(self.regression_path, kept_reg)
                regression = kept_reg
        else:
            for reg_case in regression:
                if normalize_input(reg_case.input) == norm:
                    return None, "in_regression_holdout"
                if similarity(clean_input, reg_case.input) >= NEAR_DUPLICATE:
                    return None, "near_duplicate_of_regression_holdout"

        working = self.working()
        for index, existing in enumerate(working):
            if normalize_input(existing.input) == norm:
                # Upgrade provenance/expected if a human outcome arrived for an existing
                # case, or a later correction says what the right answer was.
                if provenance == "outcome_failure" and (
                    existing.provenance != "outcome_failure"
                    or (clean_expected and clean_expected != existing.expected)
                ):
                    upgraded = existing.model_copy(
                        update={
                            "provenance": provenance,
                            "expected": clean_expected or existing.expected,
                            "notes": clean_notes or existing.notes,
                            "source_run_id": source_run_id or existing.source_run_id,
                        }
                    )
                    working[index] = upgraded
                    self._write_cases(self.working_path, working)
                    return upgraded, "upgraded"
                return None, "duplicate_working"

        cid = case_id or f"w-{_input_digest(clean_input)}"
        taken = {c.id for c in [*working, *regression]}
        if cid in taken:
            suffix = 2
            while f"{cid}-{suffix}" in taken:
                suffix += 1
            cid = f"{cid}-{suffix}"

        entry = LivingCase(
            id=cid,
            input=clean_input,
            expected=clean_expected,
            provenance=provenance,
            source_run_id=source_run_id,
            failure_signature=clean_sig,
            notes=clean_notes,
        )
        updated = self._rotate_to_cap(
            [*working, entry], spec.evolution.autopilot.max_working_cases
        )
        self._write_cases(self.working_path, updated)
        return entry, "added"

    def add_regression_case(
        self,
        spec: HarnessSpec,
        *,
        input_text: str,
        provenance: CaseProvenance,
        expected: dict[str, Any] | None = None,
        source_run_id: str | None = None,
        notes: str = "",
        case_id: str | None = None,
        remove_from_working: bool = False,
    ) -> tuple[LivingCase | None, str]:
        """Insert a scrubbed anchor into sealed ``regression.jsonl``."""
        clean_input = str(scrub_for_autopilot(spec, input_text)).strip()[:16_000]
        if not clean_input:
            return None, "empty_input"
        clean_expected = dict(scrub_for_autopilot(spec, expected or {}))
        clean_notes = str(scrub_for_autopilot(spec, notes))[:500]
        norm = normalize_input(clean_input)

        working = self.working()
        if remove_from_working:
            kept_work = [c for c in working if normalize_input(c.input) != norm]
            if len(kept_work) != len(working):
                self._write_cases(self.working_path, kept_work)
                working = kept_work
        else:
            if any(normalize_input(c.input) == norm for c in working):
                return None, "already_in_working"

        regression = self.regression()
        if any(normalize_input(c.input) == norm for c in regression):
            return None, "duplicate_regression"

        cid = case_id or f"r-{_input_digest(clean_input)}"
        taken = {c.id for c in [*working, *regression]}
        if cid in taken:
            suffix = 2
            while f"{cid}-{suffix}" in taken:
                suffix += 1
            cid = f"{cid}-{suffix}"

        entry = LivingCase(
            id=cid,
            input=clean_input,
            expected=clean_expected,
            provenance=provenance,
            source_run_id=source_run_id,
            notes=clean_notes,
        )
        updated = self._rotate_to_cap(
            [*regression, entry], spec.evolution.autopilot.max_regression_cases
        )
        self._write_cases(self.regression_path, updated)
        return entry, "added"

    def forget_runs(self, run_ids: Iterable[str]) -> int:
        """Remove every case harvested from these runs, sealed ones included.

        For erasing a person's data: a case is a copy of what they sent.
        """
        wanted, removed = set(run_ids), 0
        for path in (self.working_path, self.regression_path):
            cases = self._read_cases(path)
            kept = [case for case in cases if case.source_run_id not in wanted]
            if len(kept) != len(cases):
                self._write_cases(path, kept)
                removed += len(cases) - len(kept)
        return removed

    def graduate_cases(
        self,
        spec: HarnessSpec,
        case_ids: list[str],
        *,
        max_graduate: int = 2,
    ) -> list[str]:
        """Graduate fixed working cases to ``regression.jsonl`` while leaving >= 2 working cases."""
        working = self.working()
        if len(working) <= 2 or max_graduate <= 0:
            return []
        graduated: list[str] = []
        target_ids = set(case_ids)
        for case in list(working):
            if len(graduated) >= max_graduate or len(self.working()) <= 2:
                break
            if case.id not in target_ids or case.provenance == "seed":
                continue
            added, _reason = self.add_regression_case(
                spec,
                input_text=case.input,
                provenance="graduated",
                expected=case.expected,
                source_run_id=case.source_run_id,
                notes=f"graduated from {case.id}",
                remove_from_working=True,
            )
            if added is not None:
                graduated.append(added.id)
        return graduated

    def summary(self) -> dict[str, Any]:
        work = self.working()
        reg = self.regression()
        replay_count = 0
        if self.replay_path.is_file():
            replay_count = sum(
                1
                for line in self.replay_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        contract = self.load_contract()
        return {
            "working_cases": len(work),
            "regression_cases": len(reg),
            "replay_entries": replay_count,
            "has_contract": contract is not None,
            "criteria_count": len(contract.criteria) if contract is not None else 0,
            "working_by_provenance": _count_provenance(work),
            "regression_by_provenance": _count_provenance(reg),
        }

    def export_seed_bundle(self, *, include_regression: bool = True) -> dict[str, Any] | None:
        """Export portable scrubbed contract + living dataset cases for cloud deploy/sync."""
        if not self.exists():
            return None
        contract = self.load_contract()
        bundle: dict[str, Any] = {
            "contract": (
                contract.model_dump(mode="json", exclude_none=True)
                if contract is not None
                else None
            ),
            "working": [c.model_dump(mode="json") for c in self.working()],
        }
        if include_regression:
            bundle["regression"] = [c.model_dump(mode="json") for c in self.regression()]
        return bundle

    def import_seed_bundle(
        self,
        spec: HarnessSpec,
        bundle: dict[str, Any],
        *,
        include_regression: bool = True,
    ) -> dict[str, int]:
        """Idempotently import a portable seed bundle into this harness's living dataset."""
        raw_contract = bundle.get("contract")
        if isinstance(raw_contract, dict) and raw_contract.get("criteria"):
            self.save_contract(raw_contract)

        added_reg = 0
        if include_regression:
            for item in bundle.get("regression") or ():
                if not isinstance(item, dict) or not item.get("input"):
                    continue
                case, _ = self.add_regression_case(
                    spec,
                    input_text=str(item["input"]),
                    provenance=item.get("provenance") or "seed",
                    expected=dict(item.get("expected") or {}),
                    source_run_id=item.get("source_run_id"),
                    notes=str(item.get("notes") or ""),
                    case_id=item.get("id"),
                )
                if case is not None:
                    added_reg += 1

        added_work = 0
        for item in bundle.get("working") or ():
            if not isinstance(item, dict) or not item.get("input"):
                continue
            case, _ = self.add_working_case(
                spec,
                input_text=str(item["input"]),
                provenance=item.get("provenance") or "seed",
                expected=dict(item.get("expected") or {}),
                source_run_id=item.get("source_run_id"),
                failure_signature=str(item.get("failure_signature") or ""),
                notes=str(item.get("notes") or ""),
                case_id=item.get("id"),
            )
            if case is not None:
                added_work += 1
        return {"working_added": added_work, "regression_added": added_reg}


def _count_provenance(cases: list[LivingCase]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for case in cases:
        counts[case.provenance] = counts.get(case.provenance, 0) + 1
    return counts
