"""What the runs say: ``assess``, ``signal``, ``stats``, ``metrics`` and ``outcome``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from hiveloom.cli._app import _console, _emit_json, _guard, app, metrics_app


@app.command()
def assess(
    harness_dir: str = typer.Argument(..., help="Harness directory whose evolutions to assess."),
    min_runs: int = typer.Option(
        5, "--min-runs", min=1, help="Runs of a new version needed before judging it."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Check applied evolutions against what they predicted. Free: no model call.

    Each applied evolution recorded the signal it aimed at and which way it
    should move. This compares the old and new version's runs on that signal —
    case by case when both ran the same eval — with the success rate as a
    guard, and reports confirmed, refuted, regressed, inconclusive (with the
    runs that would settle it) or pending.
    """
    from hiveloom.evolve.assess import assess_all
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime import runner
    from hiveloom.spec.loader import load_spec

    with _guard(json_output):
        spec = load_spec(harness_dir)
        with Hive() as hive:
            runner.resolve_and_ingest(harness_dir, hive)
            assessments = assess_all(hive, spec.identity, min_runs=min_runs)
        if json_output:
            _emit_json(
                {"ok": True, "assessments": [a.model_dump(mode="json") for a in assessments]}
            )
            return
        if not assessments:
            _console.print("no applied evolutions to assess")
            return
        colours = {
            "confirmed": "green", "regressed": "red", "refuted": "red",
            "inconclusive": "yellow", "pending": "cyan",
        }
        for item in assessments:
            colour = colours[item.verdict]
            # Escaped: Rich would otherwise read "[kept]" as a markup tag and drop it.
            decision = f" \\[{item.decision.get('action')}]" if item.decision else ""
            _console.print(
                f"evolution {item.evolution_id} (#{item.counter}) "
                f"{item.old_version} -> {item.new_version}: "
                f"[{colour}]{item.verdict}[/{colour}]{decision} — aimed at "
                f"{item.target} ({item.expect})"
            )
            _console.print(f"    {item.summary}")


@app.command()
def signal(
    harness_dir: str = typer.Argument(..., help="Harness directory to locate signal for."),
    version: str | None = typer.Option(
        None, "--version", help="Harness version hash to analyse (default: the spec on disk)."
    ),
    max_signals: int = typer.Option(12, "--max-signals", min=1, max=50),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Locate where a harness version's evidence points. Free: no model call.

    Contrasts failing and successful runs feature by feature (tools called or
    erroring, steps violated, playbooks, memory entries shown, executor model,
    task size), counts the friction mechanisms a change would be judged
    by, attributes each failure to a loss class, and says how large a change
    this many runs could detect at all. `evolve` receives the same map and must
    aim its proposal at one of its targets.
    """
    from hiveloom.evolve.signal import locate_signal
    from hiveloom.logging.hive import Hive
    from hiveloom.logging.trace import spec_version_hash
    from hiveloom.runtime import runner
    from hiveloom.spec.loader import harness_path, load_spec

    with _guard(json_output):
        base = harness_path(harness_dir).parent
        spec = load_spec(harness_dir)
        with Hive() as hive:
            key = runner.resolve_and_ingest(harness_dir, hive)
            signal_map = locate_signal(
                hive,
                key,
                version=version or spec_version_hash(spec, base),
                evolution=spec.evolution,
                max_signals=max_signals,
            )
        if json_output:
            _emit_json({"ok": True, **signal_map.model_dump(mode="json")})
            return
        _console.print(
            f"[bold]{spec.name}[/bold] @ {signal_map.version} — verdict "
            f"[cyan]{signal_map.verdict}[/cyan]"
        )
        for line in signal_map.headline:
            _console.print(f"  • {line}")
        if signal_map.signals:
            table = Table(title="features vs failure")
            table.add_column("feature", style="cyan")
            table.add_column("fail with", justify="right")
            table.add_column("fail without", justify="right")
            table.add_column("p", justify="right")
            table.add_column("q", justify="right")
            table.add_column("lever")
            for item in signal_map.signals:
                table.add_row(
                    item.feature,
                    f"{item.failures_with}/{item.failures_with + item.successes_with}",
                    f"{item.failures_without}/{item.failures_without + item.successes_without}",
                    f"{item.p_value:.3g}",
                    f"{item.q_value:.3g}",
                    (item.levers[0] if item.levers else "-")
                    + ("" if item.addressable else " (frozen)"),
                )
            _console.print(table)
        if signal_map.mechanisms:
            table = Table(title="mechanisms")
            table.add_column("target", style="cyan")
            table.add_column("events", justify="right")
            table.add_column("runs", justify="right")
            table.add_column("failed runs", justify="right")
            for item in signal_map.mechanisms:
                table.add_row(
                    item.target, str(item.events), str(item.runs), str(item.failed_runs)
                )
            _console.print(table)


@app.command()
def stats(
    target: str = typer.Argument(..., help="Harness name or harness directory."),
    include_friction: bool = typer.Option(
        False, "--include-friction", help="Include indexed retries and recovered failures."
    ),
    friction_by_component: bool = typer.Option(
        False,
        "--friction-by-component",
        help="Include per-component friction (which specific mechanism, "
        "e.g. tool_error on http_get).",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Show Hive stats for a harness: success rate, cost, and turns per version.

    A harness directory is ingested on the fly (idempotent by run id) so stats
    reflect its in-folder traces even after being copied back from production.
    """
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime import runner
    from hiveloom.spec.loader import load_spec

    with _guard(json_output):
        with Hive() as hive:
            key = runner.resolve_and_ingest(target, hive)
            # A directory target knows its display name; a bare-key target is
            # left for summary() to resolve from the run history.
            yaml_path = Path(target) / "harness.yaml" if Path(target).is_dir() else Path(target)
            display = (
                load_spec(yaml_path).name
                if yaml_path.name == "harness.yaml" and yaml_path.exists()
                else None
            )
            summary = hive.summary(key, display_name=display)
            recent = hive.recent_failures(key, 5)
            outcomes = hive.outcome_summary(key)
            friction = hive.friction_summary(key) if include_friction else None
            components = (
                hive.friction_by_component(key)
                if include_friction or friction_by_component
                else None
            )

        if json_output:
            payload = {"ok": True, **summary, "recent_failures": recent, "outcomes": outcomes}
            if friction is not None:
                payload["friction"] = friction
            if components is not None:
                payload["friction_by_component"] = components
            _emit_json(payload)
            return

        _console.print(
            f"[bold]{summary['harness_name']}[/bold] — {summary['total_runs']} runs, "
            f"success rate {summary['success_rate']:.0%}, "
            f"avg cost ${summary['avg_cost_usd']:.4f}, avg turns {summary['avg_turns']:.1f}"
        )
        if summary["plain_replies"] or summary["handed_back"] or summary["missing_input"]:
            _console.print(
                f"not counted: {summary['plain_replies']} replies in plain words, "
                f"{summary['handed_back']} tasks handed back, "
                f"{summary['missing_input']} requests with a field missing"
            )
        if summary["versions"]:
            table = Table(title="per version hash")
            table.add_column("version", style="cyan")
            table.add_column("runs", justify="right")
            table.add_column("success", justify="right", style="green")
            table.add_column("avg cost", justify="right")
            table.add_column("avg turns", justify="right")
            for v in summary["versions"]:
                table.add_row(
                    v["version"],
                    str(v["runs"]),
                    f"{v['success_rate']:.0%}",
                    f"${v['avg_cost_usd']:.4f}",
                    f"{v['avg_turns']:.1f}",
                )
            _console.print(table)
            held_out = sum(v.get("swapped_runs", 0) for v in summary["versions"])
            if held_out:
                _console.print(
                    f"[yellow]{held_out} run(s) changed model mid-run and are "
                    "excluded above[/yellow] — they did not execute the harness as "
                    "declared. See the model-path table."
                )
        if summary.get("model_paths"):
            table = Table(title="per model path (runs that swapped)")
            table.add_column("version", style="cyan")
            table.add_column("model path", style="magenta")
            table.add_column("runs", justify="right")
            table.add_column("success", justify="right", style="green")
            table.add_column("avg cost", justify="right")
            for row in summary["model_paths"]:
                table.add_row(
                    row["version"],
                    row["model_path"],
                    str(row["runs"]),
                    f"{row['success_rate']:.0%}",
                    f"${row['avg_cost_usd']:.4f}",
                )
            _console.print(table)
        if summary["playbooks"]:
            table = Table(title="per playbook")
            table.add_column("playbook", style="cyan")
            table.add_column("runs", justify="right")
            table.add_column("success", justify="right", style="green")
            table.add_column("refused", justify="right", style="yellow")
            table.add_column("avg cost", justify="right")
            table.add_column("avg turns", justify="right")
            for p in summary["playbooks"]:
                table.add_row(
                    p["playbook"],
                    str(p["runs"]),
                    f"{p['success_rate']:.0%}",
                    str(p["refusals"]),
                    f"${p['avg_cost_usd']:.4f}",
                    f"{p['avg_turns']:.1f}",
                )
            _console.print(table)
        if outcomes["labelled_runs"]:
            _console.print(
                f"[bold]labelled outcomes[/bold] — {outcomes['labelled_runs']} labelled, "
                f"{outcomes['outcome_success_rate']:.0%} held up "
                f"({outcomes['failures']} rejected by the world)"
            )
        if friction is not None:
            _console.print(
                f"[bold]friction[/bold]: {friction['events']} event(s) across "
                f"{friction['runs']} run(s), {friction['recovered']} recovered"
            )
            if friction["categories"]:
                table = Table(title="friction by category")
                table.add_column("category", style="yellow")
                table.add_column("events", justify="right")
                table.add_column("runs", justify="right")
                table.add_column("recovered", justify="right", style="green")
                table.add_column("unrecovered", justify="right")
                for row in friction["categories"]:
                    table.add_row(
                        row["category"],
                        str(row["events"]),
                        str(row["runs"]),
                        str(row["recovered"]),
                        str(row["unrecovered"]),
                    )
                _console.print(table)
        if components:
            table = Table(title="friction by component")
            table.add_column("component", style="cyan")
            table.add_column("category", style="yellow")
            table.add_column("events", justify="right")
            table.add_column("runs", justify="right")
            table.add_column("failed runs", justify="right", style="red")
            table.add_column("recovered", justify="right")
            for row in components:
                table.add_row(
                    str(row["component"]),
                    row["category"],
                    str(row["events"]),
                    str(row["runs"]),
                    str(row["failed_runs"]),
                    str(row["recovered"] or 0),
                )
            _console.print(table)
        sigs = summary["failure_signatures"]
        if sigs["verdicts"]:
            _console.print("[yellow]top failure verdicts:[/yellow]")
            for v in sigs["verdicts"]:
                _console.print(f"  {v['count']}× {v['feedback']}")
        if sigs["guardrails"]:
            _console.print("[yellow]top guardrail triggers:[/yellow]")
            for g in sigs["guardrails"]:
                _console.print(f"  {g['count']}× {g['guardrail']} ({g['kind']})")


def _metric_target(target: str, hive: Any) -> str:
    """Resolve a harness directory or already-indexed harness key."""
    from hiveloom.runtime import runner

    return runner.resolve_and_ingest(target, hive)


@metrics_app.command("schema")
def metrics_schema(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON schema."),
) -> None:
    """Emit the machine-readable RunMetric ingestion contract."""
    from hiveloom.logging.metrics import RunMetric

    schema = RunMetric.model_json_schema()
    if json_output:
        _emit_json({"ok": True, "schema": schema})
    else:
        _console.print_json(data=schema)


@metrics_app.command("record")
def metrics_record(
    target: str = typer.Argument(..., help="Harness name, id, or directory."),
    run_id: str = typer.Option(..., "--run-id", help="Indexed run receiving the metric."),
    name: str = typer.Option(..., "--name", help="User-defined metric name."),
    value: float = typer.Option(..., "--value", help="Finite numeric value."),
    direction: str = typer.Option(..., "--direction", help="maximize or minimize."),
    unit: str = typer.Option(..., "--unit", help="Metric unit, for example ratio or usd."),
    source: str = typer.Option(..., "--source", help="Scorer/evaluator identity."),
    scope: str = typer.Option("run", "--scope", help="case, run, or eval."),
    metadata: str = typer.Option("{}", "--metadata", help="JSON object with bounded metadata."),
    idempotency_key: str | None = typer.Option(
        None, "--idempotency-key", help="Optional caller-owned deduplication key."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Attach one validated numeric metric to an indexed run."""
    from hiveloom.logging.hive import Hive
    from hiveloom.logging.metrics import RunMetric, record_run_metrics

    with _guard(json_output):
        parsed_metadata = json.loads(metadata)
        if not isinstance(parsed_metadata, dict):
            raise ValueError("--metadata must be a JSON object")
        metric = RunMetric(
            run_id=run_id,
            name=name,
            value=value,
            direction=direction,
            unit=unit,
            source=source,
            scope=scope,
            metadata=parsed_metadata,
            idempotency_key=idempotency_key,
        )
        with Hive() as hive:
            harness_key = _metric_target(target, hive)
            receipt = record_run_metrics(hive, harness_key, [metric])
        payload = {
            "ok": True,
            "harness_key": harness_key,
            **receipt,
            "idempotency_key": metric.resolved_idempotency_key(),
        }
        if json_output:
            _emit_json(payload)
        else:
            _console.print(
                f"[green]recorded[/green] {metric.name}={metric.value:g} {metric.unit} "
                f"for {metric.run_id} ({receipt['duplicates']} duplicate)"
            )


@metrics_app.command("import")
def metrics_import(
    target: str = typer.Argument(..., help="Harness name, id, or directory."),
    path: str = typer.Argument(..., help="NDJSON file containing RunMetric objects."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Transactionally import metrics after validating every NDJSON row."""
    from hiveloom.logging.hive import Hive
    from hiveloom.logging.metrics import load_metrics_ndjson, record_run_metrics

    with _guard(json_output):
        metrics = load_metrics_ndjson(path)
        with Hive() as hive:
            harness_key = _metric_target(target, hive)
            receipt = record_run_metrics(hive, harness_key, metrics)
        payload = {"ok": True, "harness_key": harness_key, **receipt}
        if json_output:
            _emit_json(payload)
        else:
            _console.print(
                f"[green]imported[/green] {receipt['inserted']} metric(s), "
                f"{receipt['duplicates']} duplicate(s)"
            )


@metrics_app.command("list")
def metrics_list(
    target: str = typer.Argument(..., help="Harness name, id, or directory."),
    run_id: str | None = typer.Option(None, "--run-id"),
    name: str | None = typer.Option(None, "--name"),
    source: str | None = typer.Option(None, "--source"),
    scope: str | None = typer.Option(None, "--scope"),
    model: str | None = typer.Option(None, "--model"),
    since: str | None = typer.Option(None, "--since", help="Run finish time, ISO 8601."),
    until: str | None = typer.Option(None, "--until", help="Run finish time, ISO 8601."),
    limit: int = typer.Option(1000, "--limit", min=1, max=100_000),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """List metrics and scope-safe aggregates with explicit missing counts."""
    from hiveloom.logging.hive import Hive

    with _guard(json_output):
        if scope is not None and scope not in {"case", "run", "eval"}:
            raise ValueError("--scope must be case, run, or eval")
        with Hive() as hive:
            harness_key = _metric_target(target, hive)
            filters = {
                "run_id": run_id,
                "name": name,
                "source": source,
                "scope": scope,
                "model": model,
                "since": since,
                "until": until,
            }
            metrics = hive.list_metrics(harness_key, limit=limit, **filters)
            aggregates = hive.metric_aggregates(harness_key, **filters)
        payload = {
            "ok": True,
            "harness_key": harness_key,
            "metrics": metrics,
            "aggregates": aggregates,
        }
        if json_output:
            _emit_json(payload)
            return
        table = Table(title=f"metrics: {harness_key}")
        for column in ("run", "name", "value", "unit", "scope", "source", "model"):
            table.add_column(column)
        for metric in metrics:
            table.add_row(
                metric["run_id"],
                metric["name"],
                f"{metric['value']:g}",
                metric["unit"],
                metric["scope"],
                metric["source"],
                metric["model"] or "-",
            )
        _console.print(table)
        for aggregate in aggregates:
            _console.print(
                f"[cyan]{aggregate['name']}[/cyan] ({aggregate['scope']}, "
                f"{aggregate['source']}): mean={aggregate['mean']:g}, "
                f"n={aggregate['sample_count']}, "
                f"missing={aggregate['missing_value_count']}"
            )


@app.command()
def outcome(
    run_id: str = typer.Argument(..., help="Run id to label."),
    result: str = typer.Argument(..., help="'success' or 'failure'."),
    source: str = typer.Option(
        "external", "--source", help="Who or what produced this judgement."
    ),
    detail: str = typer.Option("", "--detail", help="Why, in one line."),
    corrected_output: str = typer.Option(
        None,
        "--corrected-output",
        help="What the answer should have been: JSON or text, or @FILE to read it from a file.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Attach a real-world outcome to a completed run.

    Validators grade a run while it happens; some signals only arrive later
    and from somewhere else — a human confirmed or dismissed the proposal, the
    extracted record turned out wrong. Recording that here feeds it back into
    `stats` and `evolve` as the reward signal, without rewriting what the run
    itself did. In an autopilot harness, `--corrected-output` also turns the
    run into a graded case: later versions are measured against those values.
    """
    from hiveloom.logging.hive import Hive
    from hiveloom.spec.io_contract import parse_output

    with _guard(json_output):
        correction: Any = None
        if corrected_output is not None:
            text = corrected_output
            if text.startswith("@"):
                text = Path(text[1:]).read_text(encoding="utf-8")
            parsed = parse_output(text)
            correction = text if parsed is None else parsed
        harvest: dict[str, Any] = {}
        with Hive() as hive:
            recorded = hive.record_outcome(
                run_id, result, source=source, detail=detail
            )
            try:
                from hiveloom.evolve.autopilot.harvest import harvest_outcome

                harvest = harvest_outcome(
                    hive,
                    run_id,
                    recorded["outcome"],
                    detail=detail,
                    corrected_output=correction,
                )
            except Exception as exc:  # noqa: BLE001 - best-effort living dataset sync
                harvest = {"harvested": False, "reason": f"{type(exc).__name__}: {exc}"}
        if json_output:
            _emit_json({"ok": True, **recorded, "harvest": harvest})
            return
        _console.print(
            f"recorded [bold]{recorded['outcome']}[/bold] for {run_id} "
            f"(source: {recorded['source']})"
        )
        if correction is not None and not harvest.get("harvested"):
            _console.print(
                f"[yellow]the correction was not kept as a case:[/yellow] {harvest.get('reason')}"
            )
