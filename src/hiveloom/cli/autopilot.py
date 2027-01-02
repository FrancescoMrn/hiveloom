"""``hiveloom autopilot``: status, a manual cycle, pause, resume and rollback."""

from __future__ import annotations

import typer

from hiveloom.cli._app import _console, _emit_json, _guard, _trust_prompt, autopilot_app


@autopilot_app.command("status")
def autopilot_status_cmd(
    harness_dir: str = typer.Argument(".", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Show autopilot mode, living dataset counts, spend, worker state, and promotions."""
    from hiveloom.evolve.autopilot import autopilot_status
    from hiveloom.runtime.safety import trust as trust_mod

    with _guard(json_output):
        trust_mod.ensure_trusted(harness_dir, _trust_prompt(json_output))
        status = autopilot_status(harness_dir)
        if json_output:
            _emit_json(status)
            return
        cfg = status["config"]
        ds = status["dataset"]
        _console.print(
            f"[bold]{status['harness']}[/bold] ({status['version_hash']}) — "
            f"autopilot={'on' if cfg['enabled'] else 'off'} mode={cfg['mode']} "
            f"paused={status['paused']} running={status['running']}"
        )
        _console.print(
            f"  dataset: {ds['working_cases']} working, {ds['regression_cases']} regression, "
            f"{ds['replay_entries']} replay"
        )
        _console.print(
            f"  budget: ${status['spent_usd']:.4f} / ${cfg['max_total_usd']:.4f} "
            f"(cycles={status['cycles']}, rollbacks={status['rollbacks']})"
        )


@autopilot_app.command("run")
def autopilot_run_cmd(
    harness_dir: str = typer.Argument(".", help="Harness directory."),
    sync: bool = typer.Option(
        True,
        "--sync/--background",
        help="Run synchronously and return the outcome, or spawn detached in background.",
    ),
    model_id: str | None = typer.Option(None, "--model", help="Director provider/model-id."),
    budget: float | None = typer.Option(None, "--budget", min=0.0001, help="Cycle budget USD."),
    rounds: int | None = typer.Option(None, "--rounds", min=1, max=20, help="Max rounds."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Run one autopilot optimization cycle over the living dataset immediately."""
    from hiveloom.evolve.autopilot import run_autopilot_cycle, spawn_autopilot_worker
    from hiveloom.runtime.safety import trust as trust_mod

    with _guard(json_output):
        trust_mod.ensure_trusted(harness_dir, _trust_prompt(json_output))
        if not sync:
            spawned = spawn_autopilot_worker(harness_dir)
            if json_output:
                _emit_json({"ok": True, **spawned})
            else:
                _console.print(f"[green]spawned[/green] autopilot worker (pid {spawned['pid']})")
            return
        outcome = run_autopilot_cycle(
            harness_dir,
            director_model=model_id,
            budget_usd=budget,
            rounds=rounds,
        )
        if json_output:
            _emit_json(outcome)
        else:
            promo = outcome["promotion"]
            _console.print(
                f"[green]cycle {outcome['cycle']} finished[/green] ({outcome['program']}): "
                f"promoted={promo.get('promoted')} action={promo.get('action')}"
            )


@autopilot_app.command("pause")
def autopilot_pause_cmd(
    harness_dir: str = typer.Argument(".", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Pause automatic background triggers without editing harness.yaml."""
    from hiveloom.evolve.autopilot import pause_autopilot

    with _guard(json_output):
        res = pause_autopilot(harness_dir, paused=True)
        if json_output:
            _emit_json(res)
        else:
            _console.print("[yellow]paused[/yellow] autopilot triggers")


@autopilot_app.command("resume")
def autopilot_resume_cmd(
    harness_dir: str = typer.Argument(".", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Resume automatic background triggers after a pause."""
    from hiveloom.evolve.autopilot import pause_autopilot

    with _guard(json_output):
        res = pause_autopilot(harness_dir, paused=False)
        if json_output:
            _emit_json(res)
        else:
            _console.print("[green]resumed[/green] autopilot triggers")


@autopilot_app.command("rollback")
def autopilot_rollback_cmd(
    harness_dir: str = typer.Argument(".", help="Harness directory."),
    to_version: str | None = typer.Option(
        None, "--to", help="Target snapshot version hash (default: pre-promotion version)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Roll back the harness to its pre-promotion behavioral snapshot."""
    from hiveloom.evolve.autopilot import manual_rollback
    from hiveloom.runtime.safety import trust as trust_mod

    with _guard(json_output):
        trust_mod.ensure_trusted(harness_dir, _trust_prompt(json_output))
        res = manual_rollback(harness_dir, to_version=to_version)
        if json_output:
            _emit_json(res)
        else:
            _console.print(
                f"[green]rolled back[/green] {res['from_version']} -> {res['to_version']}"
            )
