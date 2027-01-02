"""Autonomous self-improvement lifecycle: living dataset, harvester, worker, and rollback."""

from .dataset import LivingCase, LivingDataset, autopilot_root
from .harvest import harvest_outcome, harvest_run, maybe_harvest_run
from .promote import restore_snapshot, take_snapshot
from .worker import (
    AutopilotBusy,
    autopilot_status,
    manual_rollback,
    maybe_autopilot_tick,
    pause_autopilot,
    run_autopilot_cycle,
    should_trigger_autopilot,
    spawn_autopilot_worker,
)

__all__ = [
    "AutopilotBusy",
    "LivingCase",
    "LivingDataset",
    "autopilot_root",
    "autopilot_status",
    "harvest_outcome",
    "harvest_run",
    "manual_rollback",
    "maybe_autopilot_tick",
    "maybe_harvest_run",
    "pause_autopilot",
    "restore_snapshot",
    "run_autopilot_cycle",
    "should_trigger_autopilot",
    "spawn_autopilot_worker",
    "take_snapshot",
]
