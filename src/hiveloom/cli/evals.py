"""``hiveloom eval``: validate, run, resume, report and compare local evals."""

from __future__ import annotations

import os
import signal as os_signal  # `signal` is a CLI command below
import sys
import threading
from contextlib import contextmanager
from typing import Any

import typer

from hiveloom.cli._app import _console, _emit_json, _err_console, _guard, _trust_prompt, eval_app
from hiveloom.errors import ExitCode


@contextmanager
def _stop_on_signal(eval_run_id: str, json_output: bool):
    """Make SIGINT, SIGTERM and SIGHUP stop an eval the same way, then leave at once.

    The runner records the interrupt on the manifest before re-raising. The
    worker threads cannot be stopped mid provider call and Python would join
    them at exit, so the process leaves through ``os._exit`` once that record
    is on disk: the sockets close with the process, which is all a client can
    do about a generation already in progress.

    The first signal starts the record; a second one leaves at once, record
    or not, so an operator is never stuck behind a hung write. A signal the
    caller ignored on purpose stays ignored: ``nohup`` ignores SIGHUP so an
    eval outlives its terminal.
    """
    from hiveloom.evals.runner import manifest_path

    previous: dict[int, Any] = {}

    def _leave(_signum, _frame) -> None:
        os._exit(ExitCode.INTERRUPTED)

    def _interrupt(_signum, _frame) -> None:
        for signum in tuple(previous):
            os_signal.signal(signum, _leave)
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            signum = getattr(os_signal, name, None)
            if signum is not None and os_signal.getsignal(signum) != os_signal.SIG_IGN:
                previous[signum] = os_signal.signal(signum, _interrupt)
    try:
        yield
    except (KeyboardInterrupt, typer.Abort):
        # typer.Abort is what click raises for Ctrl-C at the trust prompt.
        # Whatever goes wrong while telling the operator (a hung-up terminal
        # raises on write), the process still leaves.
        try:
            payload: dict[str, Any] = {"ok": False, "status": "interrupted"}
            if manifest_path(eval_run_id).exists():
                payload["eval_run_id"] = eval_run_id
                payload["error"] = (
                    f"interrupted; resume with: hiveloom eval resume {eval_run_id}"
                )
            else:
                payload["error"] = "interrupted before the eval started; nothing to resume"
            if json_output:
                _emit_json(payload)
            else:
                _err_console.print(f"[yellow]{payload['error']}[/yellow]")
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(ExitCode.INTERRUPTED)
    finally:
        for signum, handler in previous.items():
            if handler is not None:
                os_signal.signal(signum, handler)


@eval_app.command("schema")
def eval_schema(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON schema."),
) -> None:
    """Emit the machine-readable eval document contract without loading code."""
    from hiveloom.evals import EvalSpec

    schema = EvalSpec.model_json_schema()
    if json_output:
        _emit_json({"ok": True, "schema": schema})
    else:
        _console.print_json(data=schema)


@eval_app.command("validate")
def eval_validate(
    path: str = typer.Argument(..., help="Path to an eval YAML document."),
    approve: bool = typer.Option(False, "--approve", help="Trust referenced local code."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Resolve a dataset and scorers without running a model or exposing cases."""
    from hiveloom.evals import validate_eval_spec

    with _guard(json_output):
        approval = (lambda _path: True) if approve else _trust_prompt(json_output)
        validated = validate_eval_spec(path, approve_trust=approval)
        payload = {
            "ok": True,
            "path": str(validated.path),
            "harness_path": str(validated.harness_path),
            "schema_version": validated.spec.schema_version,
            "case_count": validated.case_count,
            "repetitions": validated.spec.repetitions,
            "dataset": validated.spec.dataset.loader,
            "scorers": [scorer.name for scorer in validated.spec.scorers],
            "identity": validated.identity.model_dump(mode="json"),
        }
        if json_output:
            _emit_json(payload)
        else:
            _console.print(
                f"[green]valid[/green] {validated.case_count} case(s), "
                f"eval {validated.identity.eval_id[:12]}"
            )


def _eval_manifest_payload(manifest: Any) -> dict[str, Any]:
    from hiveloom.evals.runner import manifest_path as eval_manifest_path

    return {
        "ok": manifest.status == "completed",
        "eval_run_id": manifest.eval_run_id,
        "status": manifest.status,
        "summary": manifest.summary(),
        "manifest_path": str(eval_manifest_path(manifest.eval_run_id)),
        "manifest": manifest.model_dump(mode="json"),
    }


def _emit_eval_manifest(manifest: Any, json_output: bool) -> None:
    payload = _eval_manifest_payload(manifest)
    if json_output:
        _emit_json(payload)
    else:
        summary = payload["summary"]
        _console.print(
            f"[green]{manifest.eval_run_id}[/green] {manifest.status}: "
            f"{summary['completed']}/{summary['total']} completed"
        )
        _console.print(f"manifest: {payload['manifest_path']}")
    if manifest.status != "completed":
        raise typer.Exit(ExitCode.RUNTIME_ERROR)


@eval_app.command("run")
def eval_run_command(
    path: str = typer.Argument(..., help="Path to an eval YAML document."),
    model: str | None = typer.Option(None, "--model", help="Run-only model override."),
    provider: str | None = typer.Option(
        None, "--provider", help="Run-only provider override."
    ),
    repetitions: int | None = typer.Option(
        None, "--repetitions", min=1, max=10_000
    ),
    concurrency: int = typer.Option(1, "--concurrency", min=1, max=128),
    infrastructure_retries: int = typer.Option(
        0, "--infrastructure-retries", min=0, max=20
    ),
    approve: bool = typer.Option(False, "--approve", help="Trust referenced local code."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Run a model/case/repetition matrix with an atomic resumable manifest."""
    from hiveloom.evals.runner import new_eval_run_id, run_eval

    with _guard(json_output):
        approval = (lambda _path: True) if approve else _trust_prompt(json_output)
        eval_run_id = new_eval_run_id()
        with _stop_on_signal(eval_run_id, json_output):
            manifest = run_eval(
                path,
                model_override=model,
                provider_override=provider,
                repetitions=repetitions,
                concurrency=concurrency,
                infrastructure_retries=infrastructure_retries,
                approve_trust=approval,
                eval_run_id=eval_run_id,
            )
        _emit_eval_manifest(manifest, json_output)


@eval_app.command("resume")
def eval_resume_command(
    eval_run_id: str = typer.Argument(..., help="Eval run id from the manifest."),
    infrastructure_retries: int | None = typer.Option(
        None, "--infrastructure-retries", min=0, max=20,
        help="Raise the total per-cell retry ceiling; existing attempts are retained.",
    ),
    approve: bool = typer.Option(False, "--approve", help="Trust referenced local code."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Resume only unfinished cells after revalidating every content digest."""
    from hiveloom.evals.runner import resume_eval

    with _guard(json_output):
        approval = (lambda _path: True) if approve else _trust_prompt(json_output)
        with _stop_on_signal(eval_run_id, json_output):
            manifest = resume_eval(
                eval_run_id, approve_trust=approval, infrastructure_retries=infrastructure_retries
            )
        _emit_eval_manifest(manifest, json_output)


@eval_app.command("status")
def eval_status_command(
    eval_run_id: str = typer.Argument(..., help="Eval run id from the manifest."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Read an eval checkpoint without loading evaluator or harness code."""
    from hiveloom.evals.runner import load_eval_manifest

    with _guard(json_output):
        manifest = load_eval_manifest(eval_run_id)
        payload = _eval_manifest_payload(manifest)
        payload["ok"] = True
        if json_output:
            _emit_json(payload)
        else:
            summary = payload["summary"]
            _console.print(
                f"[green]{manifest.eval_run_id}[/green] {manifest.status}: "
                f"{summary['completed']}/{summary['total']} completed"
            )


def _eval_output_format(format_name: str, json_output: bool) -> str:
    selected = "json" if json_output else format_name.lower()
    if selected not in {"json", "markdown"}:
        raise ValueError("eval report format must be 'json' or 'markdown'")
    return selected


@eval_app.command("report")
def eval_report_command(
    eval_run_id: str = typer.Argument(..., help="Eval run id to report."),
    format_name: str = typer.Option("json", "--format", help="json or markdown."),
    json_output: bool = typer.Option(False, "--json", help="Emit canonical JSON."),
) -> None:
    """Build a report from indexed eval state without reading raw traces."""
    from hiveloom.evals.reports import build_eval_report, render_report_markdown

    selected = _eval_output_format(format_name, json_output)
    with _guard(selected == "json"):
        report = build_eval_report(eval_run_id)
        if selected == "json":
            _emit_json({"ok": True, "report": report})
        else:
            _console.print(render_report_markdown(report), markup=False)


@eval_app.command("compare")
def eval_compare_command(
    baseline_id: str = typer.Argument(..., help="Baseline eval run id."),
    candidate_id: str = typer.Argument(..., help="Candidate eval run id."),
    format_name: str = typer.Option("json", "--format", help="json or markdown."),
    json_output: bool = typer.Option(False, "--json", help="Emit canonical JSON."),
) -> None:
    """Compare matching case/repetition cells and label unmatched cells."""
    from hiveloom.evals.reports import compare_evals, render_comparison_markdown

    selected = _eval_output_format(format_name, json_output)
    with _guard(selected == "json"):
        comparison = compare_evals(baseline_id, candidate_id)
        if selected == "json":
            _emit_json({"ok": True, "comparison": comparison})
        else:
            _console.print(render_comparison_markdown(comparison), markup=False)
