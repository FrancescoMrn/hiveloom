"""Have a strong model write the harness: ``generate`` and ``bootstrap``."""

from __future__ import annotations

import typer

from hiveloom.cli._app import _console, _emit_json, _guard, app
from hiveloom.errors import SpecError


@app.command()
def generate(
    task: str = typer.Argument(..., help="Task description to build a harness for."),
    output: str = typer.Option(..., "--output", "-o", help="Directory to create the harness in."),
    model_id: str | None = typer.Option(
        None, "--model", help="Strong model id (or provider/model-id) for generation."
    ),
    blueprint: str | None = typer.Option(
        None,
        "--blueprint",
        help="Named house-style prompt fragment (~/.hiveloom/blueprints/<name>.md or a pack).",
    ),
    self_improving: bool = typer.Option(
        False,
        "--self-improving",
        help="Run the agentic self-improving bootstrap (same as `hiveloom bootstrap`).",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Generate a harness for a task (a strong model drives the construction API).

    Sugar over the construct commands: explore → init → add/set → validate, with
    a validate/repair loop. Pass ``--self-improving`` (or use ``hiveloom bootstrap``)
    to create an autopilot-enabled harness with confined helpers and a living dataset.
    """
    from hiveloom.harness.project import ensure_project_for

    if self_improving:
        from hiveloom.harness.bootstrap import bootstrap_harness

        with _guard(json_output):
            ensure_project_for(output)
            receipt = bootstrap_harness(task, output, builder_model=model_id)
            if json_output:
                _emit_json(receipt)
            else:
                ds = receipt["dataset"]
                _console.print(
                    f"[green]bootstrapped[/green] self-improving harness '{receipt['name']}' "
                    f"in {output} ({ds['working_cases']} working, "
                    f"{ds['regression_cases']} regression seed cases)"
                )
        return

    from hiveloom.harness.generate import generate_harness

    with _guard(json_output):
        ensure_project_for(output)
        spec = generate_harness(task, output, model_id=model_id, blueprint=blueprint)
        if json_output:
            _emit_json({"ok": True, "directory": output, "name": spec.name})
        else:
            _console.print(f"[green]generated[/green] harness '{spec.name}' in {output}")


@app.command()
def bootstrap(
    task: str = typer.Argument(
        ..., help="Loose task description to build a self-improving harness for."
    ),
    output: str = typer.Option(..., "--output", "-o", help="Directory to create the harness in."),
    model_id: str | None = typer.Option(
        None, "--model", help="Builder/director model (provider/model-id or Claude model id)."
    ),
    executor_model: str | None = typer.Option(
        None, "--executor-model", help="Executor model (provider/model-id) inside the harness."
    ),
    seeds: str | None = typer.Option(
        None, "--seeds", help="Optional JSONL/YAML/JSON file or folder of sample inputs."
    ),
    example: list[str] = typer.Option(
        [], "--example", help="Example user input (repeatable)."
    ),
    mode: str = typer.Option(
        "auto_confirmed",
        "--mode",
        help="Autopilot promotion mode: manual | auto_declarative | auto_confirmed.",
    ),
    budget: float = typer.Option(
        10.0, "--budget", min=0.01, help="Total cumulative autopilot USD budget."
    ),
    cycle_budget: float = typer.Option(
        1.0, "--cycle-budget", min=0.01, help="Max USD budget per autopilot optimization cycle."
    ),
    min_failures: int = typer.Option(
        2, "--min-failures", min=1, help="Failures since last cycle required to trigger autopilot."
    ),
    min_runs: int = typer.Option(
        8, "--min-runs", min=1, help="Runs since last cycle required to trigger autopilot."
    ),
    smoke: bool = typer.Option(
        False, "--smoke", help="Smoke-test up to 2 working seed cases before completing."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Agentically bootstrap a self-improving harness and its living evaluation dataset.

    Runs the confined ``bootstrap-builder`` agent to construct ``harness.yaml``,
    author working confined Python helpers (``tools/confined/*.py``), configure
    ``evolution.autopilot``, and seed ``working.jsonl`` + sealed ``regression.jsonl``.
    ``-o hiveloom/harnesses/<slug>`` also creates the project around it when
    there is none.
    """
    from typing import cast

    from hiveloom.harness.bootstrap import bootstrap_harness
    from hiveloom.harness.project import ensure_project_for
    from hiveloom.spec.schema import AutopilotMode

    with _guard(json_output):
        if mode not in ("manual", "auto_declarative", "auto_confirmed"):
            raise SpecError(
                f"invalid --mode {mode!r}; expected manual, auto_declarative, or auto_confirmed"
            )
        ensure_project_for(output)
        receipt = bootstrap_harness(
            task,
            output,
            builder_model=model_id,
            executor_model=executor_model,
            seeds_path=seeds,
            examples=example or None,
            autopilot_mode=cast(AutopilotMode, mode),
            max_total_usd=budget,
            max_usd_per_cycle=cycle_budget,
            min_failures=min_failures,
            min_runs=min_runs,
            smoke=smoke,
        )
        if json_output:
            _emit_json(receipt)
        else:
            ds = receipt["dataset"]
            _console.print(
                f"[green]bootstrapped[/green] '{receipt['name']}' in {output} "
                f"(version {receipt['version_hash']}, autopilot={mode}, "
                f"{ds['working_cases']} working / {ds['regression_cases']} regression cases)"
            )
