"""Run and serve a harness: ``trust``, ``mcp``, ``run``, ``serve`` and ``ui``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from hiveloom.cli._app import _console, _emit_json, _fail, _guard, _trust_prompt, app, mcp_app
from hiveloom.errors import ExitCode, SpecError

_RUN_STATUS_EXIT = {
    "success": ExitCode.OK,
    "verify_failed": ExitCode.VERIFY_FAILED,
    "guardrail_halt": ExitCode.GUARDRAIL_HALT,
    "max_turns": ExitCode.RUNTIME_ERROR,
    "truncated": ExitCode.RUNTIME_ERROR,
    "error": ExitCode.RUNTIME_ERROR,
}


def _network_prompt(non_interactive: bool):
    """Ask for one run-scoped HTTP destination, or fail closed."""
    if non_interactive:
        return None

    def approve(hostname: str) -> bool:
        _console.print(
            f"[yellow]network access requested[/yellow] {hostname}\n"
            "The model is asking to send an HTTP request to this host."
        )
        return typer.confirm("Allow this host for the rest of this run?", default=False)

    return approve


@app.command()
def trust(
    harness_dir: str = typer.Argument(..., help="Harness directory to trust."),
    revoke: bool = typer.Option(False, "--revoke", help="Revoke trust instead."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Trust (or revoke trust in) a harness folder.

    Harnesses built on this machine are trusted automatically; foreign folders
    (unzipped artifacts, clones) need trust before their code hooks may run.
    CI alternative: HIVELOOM_TRUST=always|never.
    """
    from hiveloom.runtime.safety import trust as trust_mod

    with _guard(json_output):
        if revoke:
            removed = trust_mod.revoke_trust(harness_dir)
            verb = "revoked" if removed else "was not trusted"
        else:
            trust_mod.record_trust(harness_dir)
            verb = "trusted"
        if json_output:
            _emit_json({"ok": True, "directory": harness_dir, "action": verb})
        else:
            _console.print(f"[green]{verb}[/green] {harness_dir}")


@mcp_app.command("list-tools")
def mcp_list_tools_cmd(
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Connect to every declared MCP server, discover its tools, then disconnect.

    The dynamic analogue of ``catalog`` for server-defined tools: unlike
    builtins, an MCP server's tools aren't known until it's actually reached.
    A stdio server is arbitrary local exec, so this enforces the same trust
    gate as ``run``/``dry-run`` before connecting (reuses build_registry's
    bridge and closer — no second connection path).
    """
    from hiveloom.runtime.safety import trust as trust_mod
    from hiveloom.spec.loader import harness_path, load_spec, resolve_hooks
    from hiveloom.tools.registry import build_registry

    with _guard(json_output):
        yaml_path = harness_path(directory)
        base = yaml_path.parent
        trust_mod.ensure_trusted(base, _trust_prompt(json_output))
        spec = load_spec(yaml_path)
        resolve_hooks(spec, base)

        registry = build_registry(spec, base)
        try:
            tools = [
                registry.get(n) for n in registry.names() if "mcp" in registry.get(n).tags
            ]
        finally:
            registry.close()

        payload = [
            {
                "name": t.name,
                "description": t.description,
                "tags": t.tags,
                "input_schema": t.input_schema,
            }
            for t in tools
        ]
        if json_output:
            _emit_json({"ok": True, "tools": payload})
            return
        if not payload:
            _console.print("no mcp tools (mcp_servers is empty)")
            return
        table = Table(title="mcp tools")
        table.add_column("name", style="bold cyan")
        table.add_column("description")
        table.add_column("tags", style="green")
        table.add_column("input", style="yellow")
        for t in payload:
            props = ", ".join((t["input_schema"] or {}).get("properties", {})) or "-"
            table.add_row(t["name"], t["description"], ", ".join(t["tags"]), props)
        _console.print(table)


@app.command()
def run(
    harness_dir: str = typer.Argument(".", help="Harness directory to run."),
    input_value: str = typer.Option(
        None,
        "--input",
        help="Legacy FILE-or-TEXT input heuristic (deprecated; use an explicit input flag).",
    ),
    input_text: str = typer.Option(
        None, "--input-text", help="Literal input text; never interpreted as a path."
    ),
    input_file: str = typer.Option(
        None, "--input-file", help="Read input from this file; missing files are errors."
    ),
    model: str = typer.Option(
        None, "--model", help="Override model id for this run without editing the harness."
    ),
    provider: str = typer.Option(
        None, "--provider", help="Override provider for this run without editing the harness."
    ),
    expect: str = typer.Option(
        "result",
        "--expect",
        help="'result': only the declared output. 'any': also a reply in plain words.",
    ),
    run_id: str = typer.Option(
        None, "--run-id", help="Use this caller-allocated run id."
    ),
    trace_dir: str = typer.Option(
        None, "--trace-dir", help="Write this run's trace under a durable directory."
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        help="Resume a fork directory from the journal point it was created at.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Assemble the first model call without calling the model; MCP discovery does I/O.",
    ),
    stream: bool = typer.Option(
        False, "--stream", help="Stream every trace event to stdout as JSONL (result last)."
    ),
    approve: bool = typer.Option(
        False, "--approve", "-a", help="Trust the harness folder without prompting."
    ),
    sync: bool = typer.Option(
        False,
        "--sync",
        help=(
            "Linked mode: pull the latest version before the run and push the "
            "traces after (requires `hiveloom cloud link`)."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Run a harness on an input.

    ``--dry-run`` resolves hooks and prints the would-be first model call
    without calling the model API; declared MCP servers are still contacted
    for tool discovery. ``--stream`` emits each trace event as a JSON line
    while the run progresses — the embedding interface for other programs.
    ``--resume`` re-enters a directory made by ``hiveloom fork``: the parent
    run's conversation is seeded at the journal point the fork names, and no
    new task statement is added, so the run continues from that turn against
    whatever the fork's harness now says.
    Exit codes: 0 success, 1 verify failed, 2 guardrail halt, 4 runtime error.
    """
    from hiveloom.runtime import runner
    from hiveloom.runtime.safety import trust as trust_mod

    with _guard(json_output):
        if expect not in ("result", "any"):
            _fail("--expect must be result or any", json_output, ExitCode.SPEC_ERROR)
            return
        input_count = sum(
            value is not None for value in (input_value, input_text, input_file)
        )
        if (resume and input_count) or (not resume and input_count != 1):
            _fail(
                "pass exactly one of --input-text, --input-file, legacy --input, or --resume",
                json_output,
                ExitCode.SPEC_ERROR,
            )
            return
        if sync:
            from hiveloom import cloud as cloud_mod

            pulled = cloud_mod.pull(harness_dir)
            if pulled["changed"] and not (json_output or stream):
                _console.print(f"[green]pulled[/green] @ {pulled['version_hash']}")
        if approve:
            trust_mod.record_trust(harness_dir)
        if dry_run and resume:
            _fail(
                "--dry-run needs an input and cannot be used with --resume",
                json_output,
                ExitCode.SPEC_ERROR,
            )
            return
        literal_input = input_text is not None or input_file is not None
        resolved_input = input_text if input_text is not None else input_value
        if input_file is not None:
            from hiveloom.spec.loader import harness_path

            base = harness_path(harness_dir).parent
            direct = Path(input_file)
            candidates = [direct] if direct.is_absolute() else [direct, base / direct]
            selected = next((candidate for candidate in candidates if candidate.is_file()), None)
            if selected is None:
                raise SpecError(f"input file not found: {input_file}")
            resolved_input = selected.read_text(encoding="utf-8")
        if dry_run:
            info = runner.dry_run(
                harness_dir,
                resolved_input,
                literal_input=literal_input,
                model_override=model,
                provider_override=provider,
                approve_trust=_trust_prompt(json_output),
                check_input=True,
                expect=expect,
            )
            if json_output:
                _emit_json({"ok": True, "dry_run": True, **info})
            else:
                _console.print(f"[bold]dry run[/bold] — {info['name']} ({info['model']})")
                for warning in info["warnings"]:
                    _console.print(f"[yellow]warning:[/yellow] {warning}")
                _console.print(f"system:\n{info['system']}")
                _console.print(f"tools: {[t['name'] for t in info['tools']]}")
                if info.get("steps"):
                    _console.print("steps:")
                    for step in info["steps"]:
                        _console.print(
                            f"  {step['id']}: tools={step['tools']} "
                            f"required={step['require_tool_calls']} "
                            f"model_calls<={step['max_model_calls']} "
                            f"tool_calls<={step['max_tool_calls']}"
                        )
                _console.print(f"first message: {info['messages'][0]['content']}")
            return

        on_event = None
        if stream:
            def on_event(event) -> None:
                typer.echo(event.model_dump_json())

        if resume:
            from hiveloom.runtime import fork as fork_mod

            record = fork_mod.load_fork(harness_dir)
            if record is None:
                _fail(
                    f"{harness_dir} is not a fork directory (no {fork_mod.FORK_FILE}); "
                    "make one with `hiveloom fork <run_id> --at <seq>`",
                    json_output,
                    ExitCode.SPEC_ERROR,
                )
                return
            result = runner.run_harness(
                harness_dir,
                resume_messages=fork_mod.load_fork_context(harness_dir),
                lineage={
                    "parent_run_id": record.get("parent_run_id", ""),
                    "forked_at_seq": record.get("at_seq"),
                    "parent_line_hash": record.get("parent_line_hash", ""),
                    # The spilled results this fork was granted at fork time.
                    "spill_handles": record.get("spill_handles") or [],
                    "spill_manifest": record.get("spill_manifest") or [],
                    # And the notes it was granted, on the same terms.
                    "notes_manifest": record.get("notes_manifest") or [],
                },
                on_event=on_event,
                run_id=run_id,
                trace_dir=trace_dir,
                model_override=model,
                provider_override=provider,
                approve_trust=_trust_prompt(json_output or stream),
                approve_network=_network_prompt(json_output or stream),
                expect=expect,
            )
        else:
            result = runner.run_harness(
                harness_dir,
                resolved_input,
                literal_input=literal_input,
                check_input=True,
                on_event=on_event,
                run_id=run_id,
                trace_dir=trace_dir,
                model_override=model,
                provider_override=provider,
                approve_trust=_trust_prompt(json_output or stream),
                approve_network=_network_prompt(json_output or stream),
                expect=expect,
            )
        payload = runner.run_result_payload(result)
        if stream:
            typer.echo(json.dumps({"type": "run_result", **payload}))
        elif json_output:
            _emit_json(payload)
        else:
            colour = "green" if result.status == "success" else "yellow"
            plain = " (a reply in plain words)" if result.kind == "reply" else ""
            _console.print(f"[{colour}]{result.status}[/{colour}]{plain} — {result.run_id}")
            if result.output:
                _console.print(result.output)
            if result.reason:
                _console.print(f"reason: {result.reason}")
            for warning in result.warnings:
                _console.print(f"[yellow]warning:[/yellow] {warning}")
        if sync:
            from hiveloom import cloud as cloud_mod

            pushed = cloud_mod.push(harness_dir)
            if not (json_output or stream):
                _console.print(
                    f"[green]pushed[/green] {pushed['uploaded']} trace file(s) to the cloud"
                )
        raise typer.Exit(_RUN_STATUS_EXIT.get(result.status, ExitCode.RUNTIME_ERROR))


@app.command()
def serve(
    target: str = typer.Argument(".", help="Harness or project directory to serve."),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address (0.0.0.0 in containers)."),
    port: int = typer.Option(
        None, "--port", help="Bind port (default: serve.port of project.yaml, else 8080)."
    ),
    concurrency: int = typer.Option(
        None,
        "--concurrency",
        help=(
            "Concurrent runs allowed. Default 4, with one-shot runs of the same harness one "
            "at a time because they share its folder; giving a number lifts that."
        ),
    ),
    state_dir: str = typer.Option(
        None,
        "--state-dir",
        help=(
            "Keep sessions, files, data and journals here instead of in each harness's "
            ".hiveloom/ (a mounted volume, in a container)."
        ),
    ),
    approve: bool = typer.Option(
        False, "--approve", "-a", help="Trust the harness folders without prompting."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit the startup line as JSON."),
) -> None:
    """Serve one harness, or every harness of a project, as a backend API.

    Each harness answers under ``/v1/harnesses/{slug}/``: ``runs`` and
    ``messages`` do the work, ``sessions`` keep conversations, ``files`` and
    ``data`` load what a run may read, ``outcomes`` takes corrections, and
    ``openapi.json`` describes it all. A server on a single harness also
    answers at ``/v1/...``. A project answers there too: ``/v1/messages`` picks
    the harness, ``/v1/files`` and ``/v1/data`` are for all of them.
    ``GET /healthz`` reports liveness.

    Set ``HIVELOOM_API_KEY`` to require ``Authorization: Bearer`` or
    ``X-API-Key`` everywhere else. Run inputs are literal text, never file
    paths. Full reference: ``hiveloom guide http-api``. Blocks until
    interrupted.
    """
    from hiveloom import serve as serve_mod
    from hiveloom.harness.project import resolve_target
    from hiveloom.runtime.safety import trust as trust_mod

    with _guard(json_output):
        found = resolve_target(target)
        if approve:
            for base in found.harnesses.values():
                trust_mod.record_trust(base)
        if port is None:
            port = found.project.config.serve.port if found.project else 8080
        server = serve_mod.HarnessServer(
            target, host=host, port=port, concurrency=concurrency, state_dir=state_dir
        )
        info: dict[str, Any] = {
            "ok": True,
            "host": host,
            "port": server.server_address[1],
            "auth": bool(server.api_key),
            "concurrency": server.engine.capacity,
            "harnesses": server.harness_slugs(),
        }
        if server.single is None:
            info["project"] = server.project_name
        else:
            info.update(name=server.harness_name, version_hash=server.version_hash)
        if json_output:
            _emit_json(info)
        else:
            auth = "API key required" if info["auth"] else "no API key (HIVELOOM_API_KEY unset)"
            shown = f"[{host.strip('[]')}]" if ":" in host else host  # IPv6 in a URL
            origin = f"http://{shown}:{info['port']}"
            what = info.get("name") or f"project {info['project']}"
            _console.print(f"[green]serving[/green] {what} on {origin} — {auth}")
            if server.single is None:
                _console.print(f"  {origin}/v1/messages  (any of them)")
            for slug in info["harnesses"]:
                _console.print(f"  {origin}/v1/harnesses/{slug}/")
        serve_mod.serve_forever(server)


@app.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def ui(ctx: typer.Context) -> None:
    """Open the workbench: a local UI for building, running, and improving harnesses.

    A convenience wrapper around ``npx hiveloom-workbench``. The workbench is
    distributed on npm rather than with this package, because what it adds is a
    compiled web interface — something a harness running in production has no
    use for, and something this wheel should not carry for everyone who never
    opens a browser.

    ``hiveloom ui ./hiveloom`` opens on the harnesses of that project (any
    folder works). It needs no separate install: ``npx`` fetches and runs it, and it brings its
    own API, which it starts against the interpreter that has hiveloom — this
    one. Every argument is passed straight through::

        hiveloom ui --port 8770 --scan-dir ./harnesses

    Blocks until interrupted.
    """
    import shutil

    npx = shutil.which("npx")
    if npx is None:
        _console.print(
            "[yellow]the workbench needs Node[/yellow] (npx was not found on PATH)\n"
            "\n"
            "  Install Node 20+, then:  [bold]npx hiveloom-workbench[/bold]\n"
            "\n"
            "The workbench ships on npm so this package stays what runs a harness."
        )
        raise typer.Exit(code=1)

    # Replaces this process rather than wrapping it: the workbench is long-lived
    # and interactive, and an extra Python process in the middle would only add
    # a layer for Ctrl-C to traverse.
    arguments = list(ctx.args)
    if arguments and not arguments[0].startswith("-"):
        arguments[:1] = ["--scan-dir", arguments[0]]
    os.execv(npx, [npx, "--yes", "hiveloom-workbench", *arguments])
