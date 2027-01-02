"""Erase what runs left outside the session store.

Deleting a session is how an application erases one person's or one tenant's
data. The conversation is also in each run's journal, in the Hive's index of
it, and possibly in cases autopilot harvested from those runs, so all of them
go. What cannot be recalled is a version a harness already evolved into.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def erase_runs(base: Path, trace_dir: Path, runs: Sequence[dict[str, Any]]) -> None:
    """Delete the journals, spilled results, notes, Hive rows and harvested
    cases of ``runs`` (rows with ``run_id`` and, if known, ``trace_path``)."""
    from hiveloom.evolve.autopilot.dataset import LivingDataset
    from hiveloom.logging.hive import Hive

    if not runs:
        return
    run_ids = sorted({run["run_id"] for run in runs})
    for run in runs:
        recorded = run.get("trace_path")
        journal = Path(recorded) if recorded else trace_dir / f"{run['run_id']}.jsonl"
        journal.unlink(missing_ok=True)
        # Spilled results and the run's notes share one folder named after it.
        shutil.rmtree(journal.parent / "spill" / run["run_id"], ignore_errors=True)
    with Hive() as hive:
        hive.delete_runs(run_ids)
    LivingDataset(base).forget_runs(run_ids)
