"""Improve a harness: ``evolve`` and the ``proposals`` review queue."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from hiveloom.cli._app import (
    _console,
    _emit_json,
    _fail,
    _guard,
    _print_research_status,
    _print_research_steps,
    _trust_prompt,
    app,
    proposals_app,
)
from hiveloom.errors import ExitCode, ProposalQueueError, SpecError


@app.command()
def evolve(
    harness_dir: str = typer.Argument(..., help="Harness directory to evolve."),
    yes: bool = typer.Option(False, "--yes", help="Auto-apply YAML changes (never code)."),
    model_id: str | None = typer.Option(None, "--model", help="Strong model id for proposals."),
    propose: bool = typer.Option(
        False,
        "--propose",
        help="Queue the gated proposal for later review instead of applying it. "
        "--yes is ignored.",
    ),
    from_parent: bool = typer.Option(
        False,
        "--from-parent",
        help="Analyse the parent run's version instead (a fork with no runs yet).",
    ),
    notes: list[str] | None = typer.Option(
        None, "--note", help="Operator finding to inform the proposal; repeatable."
    ),
    experiment: str | None = typer.Option(
        None,
        "--experiment",
        help="Eval document to measure each change with: apply, run the eval, keep "
        "a confirmed change and revert the rest. Requires --yes.",
    ),
    rounds: int = typer.Option(
        1, "--rounds", min=1, max=10, help="Experiment rounds (with --experiment)."
    ),
    keep_inconclusive: bool = typer.Option(
        False,
        "--keep-inconclusive",
        help="With --experiment, keep a change the eval could not decide on.",
    ),
    remeasure_baseline: bool = typer.Option(
        False,
        "--remeasure-baseline",
        help="With --experiment, re-run the eval on the current version every round.",
    ),
    research: bool = typer.Option(
        False,
        "--research",
        help="Evolve autonomously: a director model runs measured rounds unattended "
        "(a research program) and queues one proposal. --model is the director.",
    ),
    charter: str | None = typer.Option(
        None, "--charter", help="With --research: the charter (default research.yaml or auto)."
    ),
    eval_file: str | None = typer.Option(
        None, "--eval", help="With --research: the eval in the harness folder (default eval.yaml)."
    ),
    budget: float | None = typer.Option(
        None, "--budget", min=0.0001, help="With --research: USD for the whole program."
    ),
    program: str | None = typer.Option(
        None, "--program", help="With --research: program name; an existing one resumes."
    ),
    tools: list[str] | None = typer.Option(
        None, "--tool",
        help="With --research: classify a tool with effects, NAME=allow|replay|deny "
        "(repeatable).",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Analyze Hive failures and propose a gated harness mutation.

    Safety configuration and metric objectives can never be changed. YAML
    changes within the mutable set auto-apply with ``--yes``; regenerated code
    always needs y/n approval. Recorded in the Hive under a new version hash. With ``--propose``,
    the gated proposal is queued (see ``hiveloom proposals``) instead of applied;
    a human reviews and applies it later via ``proposals apply``.

    ``--from-parent`` is for a fresh fork: analysis is normally scoped to the
    version on disk, which a fork has no runs for, so the failures that
    motivated the fork are invisible at exactly the moment there is most to
    say. It reads the parent version out of ``fork.yaml`` and drafts against
    those failures, applying the result to the fork's own spec.

    ``--experiment eval.yaml --yes`` turns evolution into a measured loop: each
    round applies one targeted change, runs the eval on the new version,
    assesses it case by case against the change's own prediction, and keeps it
    only if confirmed (see ``hiveloom assess``). Code changes are never
    applied in this mode.

    ``--research`` is evolution's autonomous mode: a director model reads the
    evidence, forms hypotheses and designs changes round after round,
    unattended, while the engine measures each one on copies of the harness,
    keeps only what it confirms, reads a sealed split once, and queues one
    proposal. The live harness is untouched unless ``--yes`` is given, and then
    only when the evidence is confirmed or supported. ``--program NAME``
    resumes an interrupted run. See ``hiveloom guide research``.
    """
    from hiveloom import evolve as evolve_mod
    from hiveloom.evolve import proposals as proposals_mod
    from hiveloom.harness.generate.llm import build_strong_model
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime import runner
    from hiveloom.runtime.safety import trust as trust_mod
    from hiveloom.spec.loader import harness_path, load_spec

    research_only = [flag for flag, value in (("--charter", charter), ("--eval", eval_file),
                                              ("--budget", budget), ("--program", program),
                                              ("--tool", tools)) if value]
    if research:
        if experiment is not None or propose or from_parent or notes or keep_inconclusive \
                or remeasure_baseline:
            _fail("--research cannot be combined with --experiment, --propose, --from-parent, "
                  "--note, --keep-inconclusive or --remeasure-baseline",
                  json_output, ExitCode.SPEC_ERROR)
        _evolve_research(harness_dir, model_id=model_id, rounds=rounds, apply=yes,
                         charter=charter, eval_file=eval_file, budget=budget, program=program,
                         tools=tools or [], json_output=json_output,
                         rounds_given=rounds != 1)
        return
    if research_only:
        _fail(f"{', '.join(research_only)} only apply with --research", json_output,
              ExitCode.SPEC_ERROR)

    with _guard(json_output):
        trust_mod.ensure_trusted(harness_dir, _trust_prompt(json_output))
        base = harness_path(harness_dir).parent  # the harness dir, given a dir or a yaml path
        # Load first so harness-declared extensions have registered any provider
        # named by --model. Resolving the strong model before the spec made an
        # otherwise runnable local provider look unknown and fell back to Claude.
        spec = load_spec(harness_dir)
        if experiment is not None and (propose or from_parent):
            _fail(
                "--experiment cannot be combined with --propose or --from-parent",
                json_output,
                ExitCode.SPEC_ERROR,
            )
        if experiment is not None and not yes:
            _fail(
                "--experiment applies and reverts changes on its own; pass --yes to allow it",
                json_output,
                ExitCode.SPEC_ERROR,
            )
        model = build_strong_model(model_id, base)
        if experiment is not None:
            from hiveloom.evolve.experiment import run_experiment

            def report_round(item: Any) -> None:
                if json_output:
                    return
                colour = {"kept": "green", "reverted": "yellow"}.get(item.status, "cyan")
                _console.print(
                    f"[{colour}]round {item.round}: {item.status}[/{colour}] {item.reason}"
                )

            with Hive() as hive:
                runner.resolve_and_ingest(harness_dir, hive)
                results = run_experiment(
                    harness_dir,
                    experiment,
                    model,
                    rounds=rounds,
                    keep_inconclusive=keep_inconclusive,
                    remeasure_baseline=remeasure_baseline,
                    notes=notes,
                    hive=hive,
                    approve_trust=_trust_prompt(json_output),
                    on_round=report_round,
                )
            if json_output:
                _emit_json(
                    {
                        "ok": True,
                        "rounds": [item.model_dump(mode="json") for item in results],
                        "kept": sum(1 for item in results if item.status == "kept"),
                    }
                )
            return
        with Hive() as hive:
            name = runner.resolve_and_ingest(harness_dir, hive)
            # Scoped to one version — see analyze().
            version = _analysis_version(harness_dir, spec, base, from_parent=from_parent)
            report = evolve_mod.analyze(
                hive,
                name,
                version=version,
                excerpt_config=spec.evolution.trace_excerpts,
                redaction=spec.logging.redact,
                objectives=spec.evolution.objectives,
                evolution=spec.evolution,
                analyst_notes=notes,
            )
            if report.is_empty():
                reason = _nothing_to_evolve_reason(
                    hive, name, version, from_parent=from_parent
                )
                if json_output:
                    _emit_json({"ok": True, "changed": False, "reason": reason})
                else:
                    _console.print(f"[green]nothing to evolve[/green] — {reason}")
                return

            if propose:
                record = proposals_mod.create_proposal(
                    hive,
                    spec,
                    harness_dir,
                    report,
                    model,
                    trigger="fork" if from_parent else "manual",
                )
                _emit_proposal_created(record, json_output)
                return

            proposal = evolve_mod.propose(spec, report, model)
            yaml_diff = evolve_mod.preview_yaml_changes(harness_dir, proposal)

            if yaml_diff and not json_output:
                _console.print("[yellow]proposed YAML diff[/yellow]")
                _console.print(yaml_diff)
            apply_yaml = _confirm_apply_yaml(yes, json_output)
            result = evolve_mod.apply_proposal(
                harness_dir,
                proposal,
                hive=hive,
                approve_code=_make_approve_code(base, json_output=json_output),
                approve_prose=_make_approve_prose(base, json_output=json_output),
                apply_yaml=apply_yaml,
            )

        if json_output:
            _emit_json({"ok": True, **result.model_dump()})
        else:
            if result.changed:
                _console.print(
                    f"[green]evolved[/green] to #{result.counter} "
                    f"({result.old_version_hash} -> {result.new_version_hash}): {result.rationale}"
                )
            else:
                _console.print("[yellow]no changes applied[/yellow]")
            _print_apply_leftovers(result)


def _analysis_version(
    harness_dir: str, spec: Any, base: Path, *, from_parent: bool
) -> str:
    """Which harness version's failures drive the proposal.

    Normally the spec on disk: evolving against failures from a version that
    has already been changed drafts a fix for a bug that may be gone.

    A fork is the exception that scoping cannot see. It exists *because* its
    parent failed, and until it is resumed it has no runs of its own — so the
    default reports nothing to evolve at exactly the moment there is most to
    say. ``--from-parent`` reads the parent version out of the fork's lineage
    record, so the proposal is drafted against the failures that motivated the
    fork and applied to the fork's own spec.
    """
    if not from_parent:
        from hiveloom.logging.trace import spec_version_hash

        return spec_version_hash(spec, base)

    from hiveloom.runtime import fork as fork_mod

    return fork_mod.parent_version_hash(harness_dir)


def _nothing_to_evolve_reason(
    hive: Any, name: str, version: str, *, from_parent: bool = False
) -> str:
    """Why the report is empty — the cases need different next steps.

    Analysis is scoped to one spec version, so a harness edited since its last
    failing run has failures on record that deliberately do not count.
    Reporting that as "no recorded failures" would send the user looking for a
    logging bug instead of re-running the harness.

    Under ``--from-parent`` the scoped version is the parent's, so "re-run it"
    is the wrong advice: the runs that would matter already happened, and an
    empty report means the fork is pointed somewhere with nothing on record.
    """
    stale = hive.failure_count(name)
    if from_parent:
        if stale:
            return (
                f"no failures recorded for the parent version {version} "
                f"({stale} on other versions of '{name}') — the parent run may "
                "have succeeded, or its journal was never ingested"
            )
        return f"no failures recorded for '{name}' at any version"
    if stale:
        return (
            f"no failures recorded for the current harness version "
            f"({stale} on earlier versions) — re-run the harness to collect fresh ones"
        )
    return "no recorded failures"


def _emit_proposal_created(record: Any, json_output: bool) -> None:
    if json_output:
        from hiveloom.evolve.proposals import proposal_payload

        _emit_json({"ok": True, **proposal_payload(record)})
        return
    gate = record.gate
    _console.print(
        f"[green]queued[/green] proposal {record.id} — "
        f"{len(gate.accepted)} accepted, {len(gate.rejected)} rejected, "
        f"{len(gate.code_changes)} code and "
        f"{len(gate.prose_changes)} prose change(s) pending review"
    )


def _confirm_apply_yaml(yes: bool, json_output: bool) -> bool:
    """Whether to apply gated YAML changes: ``--yes``, or an interactive y/n."""
    return yes or (
        not json_output and typer.confirm("Apply the proposed YAML changes?", default=False)
    )


def _print_apply_leftovers(result: Any) -> None:
    """Print rejected paths and file changes still awaiting approval."""
    for rej in result.rejected:
        _console.print(f"  [red]rejected[/red] {rej['path']}: {rej['reason']}")
    for pending in result.pending_code:
        _console.print(f"  [dim]pending code approval[/dim] {pending}")
    for pending in result.pending_prose:
        _console.print(f"  [dim]pending prose approval[/dim] {pending}")


def _make_approve_code(
    harness_dir: Path, *, json_output: bool, allowlist: set[str] | None = None
) -> Any:
    """Build a code-change approval callback: auto-approve ``allowlist`` paths,
    else interactive y/n (never in ``--json`` mode) — the same flow ``evolve``
    and ``proposals apply`` both use.
    """
    from hiveloom.evolve import resolve_code_change_path
    from hiveloom.evolve.evolver import CodeChange

    def approve(change: CodeChange) -> bool:
        if change.file in (allowlist or ()):
            return True
        if json_output:
            return False
        resolved = resolve_code_change_path(harness_dir, change.file)
        _console.print(f"[yellow]code change[/yellow] {resolved}: {change.rationale}")
        _console.print(change.source)
        return typer.confirm(f"Apply regenerated code to {resolved}?", default=False)

    return approve


def _make_approve_prose(
    harness_dir: Path, *, json_output: bool, allowlist: set[str] | None = None
) -> Any:
    """Build a prompt-file approval callback separate from executable code."""
    from hiveloom.evolve import resolve_code_change_path
    from hiveloom.evolve.evolver import ProseChange

    def approve(change: ProseChange) -> bool:
        if change.file in (allowlist or ()):
            return True
        if json_output:
            return False
        resolved = resolve_code_change_path(harness_dir, change.file)
        _console.print(f"[yellow]prose change[/yellow] {resolved}: {change.rationale}")
        _console.print(change.source)
        return typer.confirm(f"Apply prompt prose to {resolved}?", default=False)

    return approve


@proposals_app.command("list")
def proposals_list_cmd(
    harness_dir: str = typer.Argument(..., help="Harness name or directory."),
    status: str | None = typer.Option(
        None, "--status", help="Filter by status: pending|applied|rejected."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """List queued proposals for a harness, newest first."""
    from hiveloom.evolve import proposals as proposals_mod
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime import runner

    with _guard(json_output):
        with Hive() as hive:
            name = runner.resolve_and_ingest(harness_dir, hive)
            records = proposals_mod.list_proposals(hive, harness_name=name, status=status)
        if json_output:
            _emit_json(
                {"ok": True, "proposals": [proposals_mod.proposal_payload(r) for r in records]}
            )
            return
        if not records:
            _console.print("[green]no proposals[/green]")
            return
        table = Table()
        table.add_column("id")
        table.add_column("status")
        table.add_column("trigger")
        table.add_column("rationale")
        table.add_column("created_at")
        for r in records:
            table.add_row(r.id, r.status, r.trigger, r.rationale, r.created_at)
        _console.print(table)


@proposals_app.command("show")
def proposals_show_cmd(
    harness_dir: str = typer.Argument(
        ..., help="Harness name or directory."
    ),
    proposal_id: str = typer.Argument(..., help="Proposal id (e.g. prop_abc123)."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Show a queued proposal: its rationale, gate result, and any apply result."""
    from hiveloom.evolve import proposals as proposals_mod
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime import runner

    with _guard(json_output):
        with Hive() as hive:
            name = runner.resolve_and_ingest(harness_dir, hive)
            record = proposals_mod.get_proposal(hive, proposal_id)
        if record is None:
            raise ProposalQueueError(f"no proposal with id '{proposal_id}'")
        if record.harness_name != name:
            raise ProposalQueueError(
                f"proposal '{proposal_id}' belongs to harness '{record.harness_name}', "
                f"not '{name}'"
            )

        if json_output:
            _emit_json({"ok": True, **proposals_mod.proposal_payload(record)})
            return

        gate = record.gate
        _console.print(
            f"[bold]{record.id}[/bold] — {record.harness_name} @ {record.spec_version_hash} "
            f"[{record.status}] (trigger={record.trigger})"
        )
        _console.print(f"rationale: {record.rationale}")
        _console.print(
            f"gate: {len(gate.accepted)} accepted, {len(gate.rejected)} rejected, "
            f"{len(gate.code_changes)} code change(s), "
            f"{len(gate.prose_changes)} prose change(s)"
        )
        for rej in gate.rejected:
            _console.print(f"  [red]rejected[/red] {rej['path']}: {rej['reason']}")
        for change in gate.code_changes:
            _console.print(f"  [yellow]code change[/yellow] {change.file}: {change.rationale}")
        for change in gate.prose_changes:
            _console.print(
                f"  [yellow]prose change[/yellow] {change.file}: {change.rationale}"
            )
        apply_result = record.apply_result
        if apply_result is not None:
            _console.print(f"resolved_at: {record.resolved_at}")
            _console.print(json.dumps(apply_result, indent=2))


@proposals_app.command("apply")
def proposals_apply_cmd(
    harness_dir: str = typer.Argument(..., help="Harness directory to apply into."),
    proposal_id: str = typer.Argument(..., help="Proposal id to apply."),
    yes: bool = typer.Option(
        False, "--yes", help="Auto-apply YAML changes (never code or prose)."
    ),
    approve_code_arg: str | None = typer.Option(
        None,
        "--approve-code",
        help="Comma-separated file paths to approve for code changes.",
    ),
    approve_prose_arg: str | None = typer.Option(
        None,
        "--approve-prose",
        help="Comma-separated declared playbook prompt files to approve.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Apply a queued proposal.

    Re-derives the harness's version hash first; if it no longer matches what
    the proposal was drafted against, it fails without touching disk (the
    harness changed — regenerate; a proposal that only appends durable memory
    is exempt, since ``memory.entries.+`` resolves at apply time). Review with
    ``proposals show`` first: YAML changes apply with ``--yes`` or interactive
    confirmation, same as ``evolve`` (asked only after the trust/existence/
    staleness checks above pass); code and prose changes need their per-file
    approval flags (``--approve-code``, ``--approve-prose``) or an interactive
    y/n, fed from the stored gate result rather than a fresh proposal.

    ``--json`` is non-interactive, so there is no confirmation to give: asking
    it to apply gated YAML changes without ``--yes`` is a usage error (exit 3)
    rather than a no-op that resolves the row and loses the proposal.
    """
    from hiveloom.evolve import proposals as proposals_mod
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime.safety import trust as trust_mod

    approved_files = (
        {path for item in approve_code_arg.split(",") if (path := item.strip())}
        if approve_code_arg
        else None
    )
    approved_prose = (
        {path for item in approve_prose_arg.split(",") if (path := item.strip())}
        if approve_prose_arg
        else None
    )
    approve = _make_approve_code(
        Path(harness_dir), json_output=json_output, allowlist=approved_files
    )
    approve_prose = _make_approve_prose(
        Path(harness_dir), json_output=json_output, allowlist=approved_prose
    )

    with _guard(json_output):
        trust_mod.ensure_trusted(harness_dir, _trust_prompt(json_output))
        with Hive() as hive:
            record = proposals_mod.get_proposal(hive, proposal_id)
            if json_output and not yes and record is not None and record.gate.accepted:
                # Without --yes the confirmation callback can only answer "no"
                # here, which would apply nothing at all; say so instead of
                # handing back an ok:true that changed nothing.
                _fail(
                    f"proposal '{proposal_id}' has "
                    f"{len(record.gate.accepted)} gated YAML change(s) and --json "
                    "cannot prompt: re-run with --yes to apply them, or "
                    "'proposals reject' to discard it",
                    json_output,
                    ExitCode.SPEC_ERROR,
                )
            result = proposals_mod.apply_proposal_by_id(
                hive,
                harness_dir,
                proposal_id,
                approve_code=approve,
                approve_prose=approve_prose,
                confirm_apply_yaml=lambda: _confirm_apply_yaml(yes, json_output),
            )
        if json_output:
            _emit_json({"ok": True, "proposal_id": proposal_id, **result.model_dump()})
        else:
            if result.changed:
                _console.print(
                    f"[green]applied[/green] proposal {proposal_id} — now #{result.counter} "
                    f"({result.old_version_hash} -> {result.new_version_hash})"
                )
            else:
                _console.print(
                    f"[yellow]no changes applied[/yellow] for proposal {proposal_id} "
                    "— it is still pending"
                )
            _print_apply_leftovers(result)


@proposals_app.command("reject")
def proposals_reject_cmd(
    harness_dir: str = typer.Argument(
        ..., help="Harness name or directory."
    ),
    proposal_id: str = typer.Argument(..., help="Proposal id to reject."),
    reason: str = typer.Option("", "--reason", help="Why this proposal is being rejected."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Reject a queued proposal. Never touches harness.yaml."""
    from hiveloom.evolve import proposals as proposals_mod
    from hiveloom.logging.hive import Hive
    from hiveloom.runtime import runner

    with _guard(json_output):
        with Hive() as hive:
            name = runner.resolve_and_ingest(harness_dir, hive)
            record = proposals_mod.get_proposal(hive, proposal_id)
            if record is None:
                raise ProposalQueueError(f"no proposal with id '{proposal_id}'")
            if record.harness_name != name:
                raise ProposalQueueError(
                    f"proposal '{proposal_id}' belongs to harness '{record.harness_name}', "
                    f"not '{name}'"
                )
            proposals_mod.reject_proposal(hive, proposal_id, reason)
        if json_output:
            _emit_json({"ok": True, "proposal_id": proposal_id, "status": "rejected"})
        else:
            _console.print(f"[yellow]rejected[/yellow] proposal {proposal_id}")


def _evolve_research(harness_dir: str, *, model_id: str | None, rounds: int, apply: bool,
                     charter: str | None, eval_file: str | None, budget: float | None,
                     program: str | None, tools: list[str], json_output: bool,
                     rounds_given: bool) -> None:
    """`evolve --research`: an unattended research program, to a stop."""
    from hiveloom.evolve.research import service

    with _guard(json_output):
        classified: dict[str, str] = {}
        for item in tools:
            name, sep, mode = item.partition("=")
            if not sep or mode not in ("allow", "sandbox", "replay", "deny"):
                raise SpecError(f"--tool {item!r}: use NAME=allow|sandbox|replay|deny")
            classified[name.strip()] = mode
        result = service.autonomous(
            harness_dir, program=program, charter_path=charter, eval_file=eval_file,
            director=model_id, budget=budget, rounds=rounds if rounds_given else None,
            tools=classified or None, apply=apply, approve_trust=_trust_prompt(json_output),
        )
        status = result["status"]
        if json_output:
            _emit_json({"ok": True, "mode": "research", **result})
            return
        _print_research_steps([{"unit": unit} for unit in result["steps"]])
        _print_research_status(status)
        if status.get("awaiting"):
            _console.print(f"waiting for the contract to be approved: hiveloom research "
                           f"contract {harness_dir} --name {result['program']}")
        if result["applied"]:
            _console.print(f"[green]applied[/green] the promotion → "
                           f"{result['applied']['new_version_hash']}")
        elif status.get("promotion") and status["promotion"]["status"] == "pending":
            _console.print(f"review and apply: hiveloom proposals apply {harness_dir} "
                           f"{status['promotion']['proposal_id']} --yes")
        if result["report"]:
            _console.print(f"report: {result['report']}")
