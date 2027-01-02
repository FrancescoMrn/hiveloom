"""Read and re-enter past runs: ``trace``, ``traces``, ``fork``, ``lineage``, ``friction``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from hiveloom.cli._app import _console, _emit_json, _fail, _guard, app, friction_app, traces_app
from hiveloom.errors import ExitCode, SpecError


def _optional_bool(value: str | None, option: str) -> bool | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in {"true", "1", "yes"}:
        return True
    if normalized in {"false", "0", "no"}:
        return False
    raise SpecError(f"{option} must be true or false")


@app.command()
def trace(
    run_id: str = typer.Argument(..., help="Run id to display (e.g. run_abc123)."),
    directory: str | None = typer.Option(
        None, "--dir", "-d", help="Harness dir to ingest first if the run is unknown."
    ),
    materialize: int | None = typer.Option(
        None,
        "--materialize",
        "-m",
        help="Reconstruct the exact model request at this event seq and print it.",
    ),
    verify: bool = typer.Option(
        False, "--verify", help="Check the journal's append-only hash chain."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Show a run's trace: its summary and ordered events.

    Runs are ingested automatically by ``run``; pass ``--dir`` to ingest a
    harness's in-folder traces first (e.g. for a copied-back deployment).

    ``--materialize <seq>`` folds the journal back into the ``(system,
    messages, tools)`` triple that went to the model at that point — the
    conversation is recorded progressively, so a request is reconstructed
    rather than stored. ``--verify`` checks the hash chain instead: every
    event commits to the sha256 of the line before it, so an edited or
    removed line is reported with the position it broke at.
    """
    import json as _json

    from hiveloom.logging.hive import Hive
    from hiveloom.logging.journal import state_at, verify_chain
    from hiveloom.logging.trace import payload_hash
    from hiveloom.runtime import runner

    with _guard(json_output):
        with Hive() as hive:
            if directory is not None:
                runner.resolve_and_ingest(directory, hive)
            run = hive.get_run(run_id)
        if run is None:
            _fail(f"run '{run_id}' not found in the Hive", json_output, ExitCode.SPEC_ERROR)
            return

        events: list[dict[str, Any]] = []
        trace_path = run.get("trace_path")
        trace_file = Path(trace_path) if trace_path else None
        if trace_file is not None and trace_file.is_file():
            events = [
                _json.loads(line)
                for line in trace_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]

        if verify:
            if trace_file is None or not trace_file.is_file():
                detail = (
                    f"pruned at {run['trace_pruned_at']}"
                    if run.get("trace_pruned_at")
                    else "missing"
                )
                _fail(
                    f"trace file for '{run_id}' is {detail}",
                    json_output,
                    ExitCode.SPEC_ERROR,
                )
                return
            chain = verify_chain(trace_file)
            if json_output:
                _emit_json(
                    {
                        "ok": chain.ok,
                        "run_id": run_id,
                        "chained": chain.chained,
                        "checked": chain.checked,
                        "broken_at": chain.broken_at,
                        "reason": chain.reason,
                    }
                )
            else:
                colour = "green" if chain.ok and chain.chained else (
                    "yellow" if chain.ok else "red"
                )
                _console.print(f"[{colour}]{chain.summary()}[/{colour}]")
            if not chain.ok:
                raise typer.Exit(ExitCode.RUNTIME_ERROR)
            return

        if materialize is not None:
            target = next((e for e in events if e.get("seq") == materialize), None)
            if target is None:
                _fail(
                    f"no event with seq {materialize} in run '{run_id}'",
                    json_output,
                    ExitCode.SPEC_ERROR,
                )
                return
            # A model_call is emitted *after* the context events it consumed,
            # so its request is everything strictly before it.
            is_call = target.get("type") == "model_call"
            state = state_at(events, materialize, inclusive=not is_call)
            request = state.as_request()
            recorded = (target.get("payload") or {}).get("messages_hash")
            faithful = recorded is None or recorded == payload_hash(state.messages)
            if json_output:
                _emit_json(
                    {
                        "ok": True,
                        "run_id": run_id,
                        "seq": materialize,
                        "type": target.get("type"),
                        "faithful": faithful,
                        "request": request,
                    }
                )
                return
            if not faithful:
                _console.print(
                    "[yellow]warning:[/yellow] a context_assemble hook patched this "
                    "request without persisting it; the reconstruction below is the "
                    "conversation as journalled, not what went on the wire."
                )
            _console.print(_json.dumps(request, indent=2))
            return

        if json_output:
            _emit_json({"ok": True, "run": run, "events": events})
            return
        _console.print(
            f"[bold]{run['run_id']}[/bold] — {run['harness_name']} "
            f"@ {run['harness_version_hash']}  [{_status_colour(run['status'])}]"
            f"{run['status']}[/{_status_colour(run['status'])}]"
        )
        _console.print(
            f"turns={run['turns']}  cost=${run['cost_usd']:.4f}  "
            f"duration={run['duration_seconds']:.2f}s"
        )
        if run.get("reason"):
            _console.print(f"reason: {run['reason']}")
        if run.get("trace_pruned_at"):
            _console.print(f"[dim]raw journal pruned at {run['trace_pruned_at']}[/dim]")
        for event in events:
            _console.print(f"  [dim]{event['seq']:>3}[/dim] {event['type']}")


@traces_app.command("prune")
def traces_prune(
    target: str = typer.Argument(..., help="Harness directory whose trace policy applies."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Plan and report deletions without changing files or the Hive."
    ),
    yes: bool = typer.Option(False, "--yes", help="Apply the configured retention policy."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Plan or apply explicit age, count, and byte limits for raw journals."""
    from hiveloom.logging.hive import Hive
    from hiveloom.logging.retention import prune_trace_root
    from hiveloom.runtime.safety import trust
    from hiveloom.spec.loader import harness_path, load_spec

    with _guard(json_output):
        yaml_path = harness_path(target)
        if not yaml_path.exists():
            raise SpecError(f"no harness spec found at {yaml_path}")
        trust.ensure_trusted(yaml_path.parent)
        spec = load_spec(yaml_path)
        if spec.logging.retention is None:
            raise SpecError("logging.retention is not configured")
        if not dry_run and not yes:
            raise SpecError("pass --dry-run to inspect the plan or --yes to apply it")
        configured = Path(spec.logging.trace_dir).expanduser()
        trace_root = (
            configured.resolve()
            if configured.is_absolute()
            else (yaml_path.parent / configured).resolve()
        )
        if dry_run:
            plan = prune_trace_root(
                trace_root,
                spec.logging.retention,
                dry_run=True,
            )
        else:
            with Hive() as hive:
                # Raw evidence is not removed until every valid candidate has
                # an indexed record that can survive its journal.
                hive.ingest_dir(trace_root)
                plan = prune_trace_root(
                    trace_root,
                    spec.logging.retention,
                    hive=hive,
                )
        payload = {"ok": True, "dry_run": dry_run, **plan.to_dict()}
        if json_output:
            _emit_json(payload)
            return
        verb = "would prune" if dry_run else "pruned"
        _console.print(
            f"[bold]{verb} {payload['selected_runs']} trace(s)[/bold] "
            f"({payload['selected_bytes']} bytes) under {payload['root']}"
        )
        for item in payload["selected"]:
            _console.print(
                f"  {item['run_id']}  {item['size']} bytes  {', '.join(item['reasons'])}"
            )
        if not payload["limits_satisfied"]:
            _console.print(
                "[yellow]configured limits cannot be met while preserving protected files[/yellow]"
            )


@app.command()
def fork(
    run_id: str = typer.Argument(..., help="Parent run to fork (e.g. run_abc123)."),
    at: int | None = typer.Option(
        None, "--at", help="Journal seq of the model call to re-enter (default: the last)."
    ),
    name: str | None = typer.Option(
        None, "--name", "-n", help="Fork name inside the harness (default: <run_id>-<seq>)."
    ),
    directory: str | None = typer.Option(
        None, "--dir", "-d", help="Write the fork here instead, outside the harness."
    ),
    source: str | None = typer.Option(
        None, "--from", help="Harness folder to take files from (default: inferred)."
    ),
    list_points: bool = typer.Option(
        False, "--list", help="List the run's fork points and exit."
    ),
    model: str | None = typer.Option(
        None, "--model", help="Replay the prefix on this model instead (an A/B)."
    ),
    provider: str | None = typer.Option(
        None, "--provider", help="Provider serving --model (default: the parent's)."
    ),
    allow_drift: bool = typer.Option(
        False,
        "--allow-drift",
        help="Fork even though a harness file has changed since the parent run.",
    ),
    ingest_dir: str | None = typer.Option(
        None, "--ingest", help="Harness dir to ingest first if the run is unknown."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Re-enter a finished run at one of its model calls.

    Materialises a new harness directory holding the harness that actually
    produced the parent run (reconstructed from its journal snapshot and
    checked against the working folder), a ``fork.yaml`` lineage record, and
    the folded conversation at that point. Edit the fork's ``harness.yaml``,
    then ``hiveloom run <dir> --resume`` to replay the identical prefix
    against the changed harness.

    Fork points are model calls: the state immediately before one is by
    construction a valid provider request, where an arbitrary seq can land
    mid-turn. ``--list`` shows them.

    ``--model`` makes the commonest edit at fork time — replay this exact
    prefix on a different model. It rewrites the fork's spec (through the same
    validated path as ``hiveloom set``), so the fork is a clean sample of a
    different harness version: identical prefix, one variable, and both arms
    keep their own fitness bucket. ``hiveloom lineage`` reads the result.

    The fork lands at ``<harness>/.hiveloom/forks/<name>``: an experiment on a
    harness belongs inside it, so a folder of harnesses stays a folder of
    harnesses and archiving one takes its experiments along. Forking a fork
    puts the new one beside it under the same original harness rather than
    nesting. ``--dir`` opts out for a one-off somewhere else — your own shell,
    your own choice — but the workbench has no such escape hatch.
    """
    from hiveloom.logging.hive import Hive
    from hiveloom.logging.journal import read_events
    from hiveloom.runtime import fork as fork_mod
    from hiveloom.runtime import runner

    with _guard(json_output):
        with Hive() as hive:
            if ingest_dir is not None:
                runner.resolve_and_ingest(ingest_dir, hive)
            run = hive.get_run(run_id)
        if run is None:
            _fail(f"run '{run_id}' not found in the Hive", json_output, ExitCode.SPEC_ERROR)
            return
        trace_path = run.get("trace_path")
        trace_file = Path(trace_path) if trace_path else None
        if trace_file is None or not trace_file.is_file():
            detail = (
                f"pruned at {run['trace_pruned_at']}"
                if run.get("trace_pruned_at")
                else "missing"
            )
            _fail(
                f"the journal for '{run_id}' is {detail}",
                json_output,
                ExitCode.SPEC_ERROR,
            )
            return

        if list_points:
            points = fork_mod.fork_points(read_events(trace_file))
            if json_output:
                _emit_json(
                    {
                        "ok": True,
                        "run_id": run_id,
                        "fork_points": [
                            {
                                "seq": p.seq,
                                "turn": p.turn,
                                "phase": p.phase,
                                "num_messages": p.num_messages,
                            }
                            for p in points
                        ],
                    }
                )
                return
            if not points:
                _console.print("[yellow]no fork points — this run made no model calls[/yellow]")
                return
            _console.print(f"[bold]{run_id}[/bold] — {len(points)} fork point(s)")
            for point in points:
                _console.print(f"  [dim]{point.seq:>3}[/dim] {point.label()}")
            return

        if directory is not None:
            target: str | Path = directory
        else:
            # Named after the parent run and the point in it, because that is
            # what distinguishes two forks of the same harness from each other.
            slug = name or f"{run_id.replace('run_', '')}-{at if at is not None else 'last'}"
            origin = (
                Path(source)
                if source is not None
                else fork_mod.find_harness_source(trace_file)
            )
            if origin is None:
                _fail(
                    f"cannot locate the harness folder that owns {trace_file}; "
                    "pass --from <harness dir>, or --dir to write the fork elsewhere",
                    json_output,
                    ExitCode.SPEC_ERROR,
                )
                return
            target = fork_mod.fork_target(origin, slug)
        result = fork_mod.create_fork(
            trace_file,
            target,
            at=at,
            source_dir=source,
            allow_drift=allow_drift,
            model=model,
            model_provider=provider,
        )
        if json_output:
            _emit_json(
                {
                    "ok": True,
                    "directory": str(result.directory),
                    "parent_run_id": result.parent_run_id,
                    "at_seq": result.at_seq,
                    "turn": result.turn,
                    "messages": result.messages,
                    "warnings": result.warnings,
                    "model_override": result.model_override,
                    "version_hash": result.version_hash,
                    "trust_inherited": result.trust_inherited,
                }
            )
            return
        _console.print(
            f"[green]forked[/green] {result.parent_run_id} @ seq {result.at_seq} "
            f"(turn {result.turn}, {result.messages} messages) -> {result.directory}"
        )
        if result.model_override:
            _console.print(
                f"  model: [magenta]{result.model_override['from']}[/magenta] -> "
                f"[magenta]{result.model_override['provider']}:"
                f"{result.model_override['model']}[/magenta]  "
                f"[dim](version {result.version_hash})[/dim]"
            )
        for warning in result.warnings:
            _console.print(f"[yellow]warning:[/yellow] {warning}")
        _console.print(
            f"[dim]edit {result.directory}/harness.yaml, then: "
            f"hiveloom run {result.directory} --resume[/dim]"
        )


@app.command()
def lineage(
    run_id: str = typer.Argument(..., help="Run to show the fork tree around."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Show a run's children and the parent it came from.

    A fork shares its parent's journal up to the seq it re-entered at, so the
    two are comparable on that identical prefix — which is what makes a fork a
    controlled experiment rather than a second, unrelated run.
    """
    from hiveloom.logging.hive import Hive

    with _guard(json_output):
        with Hive() as hive:
            tree = hive.lineage(run_id)
        if tree["run"] is None:
            _fail(f"run '{run_id}' not found in the Hive", json_output, ExitCode.SPEC_ERROR)
            return
        if json_output:
            _emit_json({"ok": True, **tree})
            return

        def _line(row: dict[str, Any], prefix: str = "") -> str:
            status = row.get("status", "?")
            colour = _status_colour(status)
            cost = row.get("cost_usd") or 0.0
            # The version hash and model path are the two things that can
            # differ between arms sharing a prefix; showing them is what makes
            # the comparison readable as an experiment.
            executed = row.get("model_path") or "(pre-1.0)"
            return (
                f"{prefix}[bold]{row['run_id']}[/bold] "
                f"[{colour}]{status}[/{colour}]  "
                f"turns={row.get('turns', 0)}  cost=${cost:.4f}  "
                f"[dim]{row.get('harness_version_hash', '')}[/dim] "
                f"[magenta]{executed}[/magenta]"
            )

        for ancestor in reversed(tree["ancestors"]):
            if ancestor.get("missing"):
                _console.print(f"[dim]{ancestor['run_id']} (not ingested)[/dim]")
                continue
            _console.print(_line(ancestor))
        run = tree["run"]
        if run.get("parent_run_id"):
            _console.print(
                f"[dim]  forked from {run['parent_run_id']} "
                f"at seq {run.get('forked_at_seq')}[/dim]"
            )
        _console.print(_line(run, prefix="> "))
        children = tree.get("children") or tree["forks"]
        if not children:
            _console.print("[dim]no forks from this run[/dim]")
            return
        forks = [c for c in children if (c.get("lineage_kind") or "fork") == "fork"]
        # Written by 1.2 to 1.4, when a harness could hand its task to another.
        delegated = [c for c in children if c.get("lineage_kind") == "delegation"]
        if forks:
            _console.print(
                f"[bold]{len(forks)} fork(s)[/bold] — identical prefix, one change each"
            )
            for child in forks:
                _console.print(_line(child, prefix=f"  @seq {child.get('forked_at_seq')}  "))
        if delegated:
            _console.print(
                f"[bold]{len(delegated)} delegated run(s)[/bold] — another harness "
                "did the work; its cost is included in the parent's"
            )
            for child in delegated:
                _console.print(_line(child, prefix="  -> "))


@friction_app.command("list")
def friction_list(
    target: str = typer.Argument(..., help="Harness name, id, or harness directory."),
    category: str | None = typer.Option(None, "--category", help="Filter by category."),
    component: str | None = typer.Option(None, "--component", help="Filter by component."),
    recovered: str | None = typer.Option(
        None, "--recovered", help="Filter by recovery state: true or false."
    ),
    model: str | None = typer.Option(
        None, "--model", help="Filter by requested, effective, or legacy model path."
    ),
    since: str | None = typer.Option(None, "--since", help="ISO timestamp lower bound."),
    until: str | None = typer.Option(None, "--until", help="ISO timestamp upper bound."),
    limit: int = typer.Option(100, "--limit", help="Maximum records to return."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """List indexed run friction without opening raw journals."""
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime import runner

    with _guard(json_output):
        if limit < 1 or limit > 1000:
            raise SpecError("--limit must be between 1 and 1000")
        recovered_value = _optional_bool(recovered, "--recovered")
        with Hive() as hive:
            key = runner.resolve_and_ingest(target, hive)
            records = hive.list_friction(
                key,
                category=category,
                component=component,
                recovered=recovered_value,
                model=model,
                since=since,
                until=until,
                limit=limit,
            )
        if json_output:
            _emit_json(
                {"ok": True, "harness_key": key, "count": len(records), "friction": records}
            )
            return
        if not records:
            _console.print("[dim]no indexed friction matched[/dim]")
            return
        table = Table(title=f"run friction for {key}")
        table.add_column("time", style="dim")
        table.add_column("run")
        table.add_column("category", style="yellow")
        table.add_column("component")
        table.add_column("recovered", justify="center")
        table.add_column("summary")
        for record in records:
            table.add_row(
                record.get("timestamp") or "",
                record["run_id"],
                record["category"],
                record.get("component") or "",
                "yes" if record["recovered"] else "no",
                record["summary"],
            )
        _console.print(table)


def _status_colour(status: str) -> str:
    return "green" if status == "success" else "yellow"
