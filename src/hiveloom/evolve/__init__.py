"""Evolution: analyze Hive failures and propose gated harness mutations."""

from hiveloom.evolve.analyzer import (
    AttemptRecord,
    FailureReport,
    analyze,
    queued_attempt_history,
)
from hiveloom.evolve.evidence import IncidentEvidence, IncidentPacket
from hiveloom.evolve.evolver import (
    ApplyResult,
    MutationProposal,
    ObjectiveExpectation,
    ProseChange,
    apply_proposal,
    gate,
    preview_yaml_changes,
    propose,
    resolve_code_change_path,
)
from hiveloom.evolve.metric_evidence import MetricEvidence

__all__ = [
    "ApplyResult",
    "AttemptRecord",
    "FailureReport",
    "IncidentEvidence",
    "IncidentPacket",
    "MetricEvidence",
    "MutationProposal",
    "ObjectiveExpectation",
    "ProseChange",
    "analyze",
    "apply_proposal",
    "gate",
    "preview_yaml_changes",
    "propose",
    "queued_attempt_history",
    "resolve_code_change_path",
]
