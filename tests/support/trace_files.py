"""Write small, well-formed run traces for tests that only need the file."""

from __future__ import annotations

import json
from pathlib import Path


def write_trace(
    path: Path,
    run_id: str,
    *,
    name: str = "h",
    harness_id: str = "",
    version: str = "v1",
    status: str = "success",
    verifications: list[tuple[bool, str]] | None = None,
    guardrails: list[tuple[str, str, str]] | None = None,
) -> Path:
    """Write a minimal but well-formed run trace JSONL file."""
    seq = 0

    def env(etype: str, payload: dict, ts: str) -> str:
        nonlocal seq
        event = {
            "run_id": run_id,
            "harness_name": name,
            "harness_id": harness_id,
            "harness_version_hash": version,
            "seq": seq,
            "timestamp": ts,
            "type": etype,
            "payload": payload,
        }
        seq += 1
        return json.dumps(event)

    lines = [env("run_started", {"input": "x"}, "2026-01-01T00:00:00+00:00")]
    for passed, feedback in verifications or []:
        lines.append(
            env("verification_result", {"verifier": "v", "passed": passed, "feedback": feedback},
                "2026-01-01T00:00:01+00:00")
        )
    for guardrail, kind, reason in guardrails or []:
        lines.append(
            env("guardrail_triggered", {"guardrail": guardrail, "kind": kind, "reason": reason},
                "2026-01-01T00:00:01+00:00")
        )
    lines.append(
        env(
            "run_finished",
            {"status": status, "turns": 3, "cost_usd": 0.02, "duration_seconds": 1.5, "reason": ""},
            "2026-01-01T00:00:02+00:00",
        )
    )
    file_path = path / f"{run_id}.jsonl"
    file_path.write_text("\n".join(lines) + "\n")
    return file_path
