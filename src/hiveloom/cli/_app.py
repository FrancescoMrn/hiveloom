"""The Typer apps, and the output, error and prompt helpers every command shares."""

from __future__ import annotations

import json
from typing import Any

import typer
from rich.console import Console

from hiveloom.errors import ExitCode, HiveloomError, SpecError

app = typer.Typer(
    name="hiveloom",
    help="Generate, run, and evolve agent harnesses on the fly.",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback(invoke_without_command=True)
def _main(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        is_eager=True,
        help="Show the installed hiveloom version and exit.",
    ),
) -> None:
    """Generate, run, and evolve agent harnesses on the fly."""
    if version:
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as _version

        try:
            typer.echo(_version("hiveloom"))
        except PackageNotFoundError:  # a source tree with no installed dist
            typer.echo("unknown (hiveloom is not installed in this environment)")
        raise typer.Exit(ExitCode.OK)


add_app = typer.Typer(help="Add a tool, validator, guardrail, hook, or skill to a harness.")
app.add_typer(add_app, name="add")
proposals_app = typer.Typer(help="Review, apply, or reject queued evolution proposals.")
app.add_typer(proposals_app, name="proposals")
memory_app = typer.Typer(
    help="Inspect and edit a harness's durable memory (spec `memory.entries`)."
)
app.add_typer(memory_app, name="memory")
friction_app = typer.Typer(help="Query recovered retries and other indexed run friction.")
app.add_typer(friction_app, name="friction")
traces_app = typer.Typer(help="Manage raw trace files under a validated Hiveloom root.")
app.add_typer(traces_app, name="traces")
mcp_app = typer.Typer(help="Inspect the MCP servers a harness declares.")
app.add_typer(mcp_app, name="mcp")
autopilot_app = typer.Typer(
    help="Inspect, run, pause, resume, or roll back a harness's autonomous self-improvement loop."
)
app.add_typer(autopilot_app, name="autopilot")
metrics_app = typer.Typer(help="Record, import, and query numeric run metrics.")
app.add_typer(metrics_app, name="metrics")
eval_app = typer.Typer(help="Validate and run versioned local evaluations.")
app.add_typer(eval_app, name="eval")
research_app = typer.Typer(
    help="Research programs: a director model improves a harness through measured experiments."
)
app.add_typer(research_app, name="research")


_console = Console()
_err_console = Console(stderr=True)


def _emit_json(payload: dict[str, Any]) -> None:
    # Machine-readable contract: plain bytes, never through rich (which
    # injects ANSI codes under FORCE_COLOR and breaks downstream json.loads).
    # Flushed: `serve --json` keeps running, and whoever started it is waiting
    # for this line on a pipe.
    print(json.dumps(payload, indent=2), flush=True)


def _fail(message: str, json_output: bool, code: int) -> None:
    if json_output:
        print(json.dumps({"ok": False, "error": message}, indent=2))
    else:
        _err_console.print(f"[red]error:[/red] {message}")
    raise typer.Exit(code)


def _guard(json_output: bool):
    """Return a context manager that turns hiveloom errors into clean exits."""

    class _Guard:
        def __enter__(self) -> _Guard:
            return self

        def __exit__(self, exc_type, exc, _tb) -> bool:
            if exc is None:
                return False
            # Commands deliberately use typer.Exit for their documented
            # status; it is not an untranslated runtime failure.
            if isinstance(exc, typer.Exit):
                return False
            if isinstance(exc, SpecError):
                _fail(str(exc), json_output, ExitCode.SPEC_ERROR)
            if isinstance(exc, HiveloomError):
                _fail(str(exc), json_output, ExitCode.RUNTIME_ERROR)
            if isinstance(exc, (KeyError, ValueError)):
                _fail(str(exc).strip("'\""), json_output, ExitCode.SPEC_ERROR)
            # A command must never leak a traceback or accidentally use the
            # verify-failed exit code for an untranslated runtime failure.
            message = str(exc) or type(exc).__name__
            _fail(message, json_output, ExitCode.RUNTIME_ERROR)

    return _Guard()


def _trust_prompt(json_output: bool):
    """An interactive trust-approval callback, or None in non-interactive modes."""
    if json_output:
        return None

    def approve(path: str) -> bool:
        _console.print(
            f"[yellow]untrusted harness[/yellow] {path}\n"
            "Its code hooks will run with your permissions."
        )
        return typer.confirm("Trust this harness folder?", default=False)

    return approve


def _added(json_output: bool, kind: str, ident: str | None) -> None:
    if json_output:
        _emit_json({"ok": True, "added": kind, "ref": ident})
    else:
        _console.print(f"[green]added[/green] {kind} {ident}")


def _print_research_steps(steps: list[dict[str, Any]]) -> None:
    for step in steps:
        _console.print(f"[cyan]{step['unit']:>11}[/cyan]  {step.get('outcome', '')}")


def _print_research_status(status: dict[str, Any]) -> None:
    _console.print(
        f"[bold]{status['name']}[/bold]  {status['status']} · unit [cyan]{status['unit']}[/cyan]"
        f" · round {status['round']} · incumbent {status['incumbent']}"
    )
    for pool, values in status["budget"].items():
        _console.print(f"  {pool:<13} ${values['spent']:.4f} of ${values['size']:.4f}")
    for experiment in status["experiments"]:
        early = f" (stopped: {experiment['stopped_early']})" if experiment["stopped_early"] else ""
        kept = " [green]kept[/green]" if experiment["kept"] else ""
        _console.print(
            f"  {experiment['id']} {experiment['hypothesis']} → {experiment['candidate']}: "
            f"{experiment['verdict']}{early}{kept}"
        )
    if status["stop_reason"]:
        _console.print(
            f"stopped: {status['stop_reason']['condition']} — {status['stop_reason']['detail']}"
        )
    if status["promotion"]:
        _console.print(
            f"promotion: proposal {status['promotion']['proposal_id']} "
            f"({status['promotion']['status']}, evidence {status['promotion']['strength']})"
        )
