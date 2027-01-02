"""Read-only commands: the schema, the catalog, models, extensions, guides, validation."""

from __future__ import annotations

import os
from pathlib import Path

import typer
from rich.table import Table

from hiveloom.cli._app import _console, _emit_json, _err_console, _fail, _guard, _trust_prompt, app
from hiveloom.errors import ExitCode, SpecError
from hiveloom.harness import catalog as catalog_mod
from hiveloom.spec import annotate
from hiveloom.spec.loader import spec_warnings, validate_harness


@app.command()
def schema(
    annotated: bool = typer.Option(
        False, "--annotated", help="Emit an annotated YAML template instead of JSON schema."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit the JSON schema."),
) -> None:
    """Emit the harness contract.

    Default/``--json``: the JSON schema. ``--annotated``: a commented YAML
    template (a valid spec with placeholders). This is how an external LLM
    learns the contract. Next: run ``init`` then ``add``/``set``.
    """
    if annotated:
        # Raw write (no rich soft-wrapping, which would corrupt the YAML).
        typer.echo(annotate.annotated_template(), nl=False)
        return
    _emit_json(annotate.json_schema())


@app.command()
def catalog(
    kind: str = typer.Argument(
        ...,
        help=(
            "One of: tools, guardrails, validators, policies, compaction, hooks, "
            "datasets, scorers."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """List catalog entries of ``kind`` (builtins + registered extensions).

    Use this before ``add`` to learn valid ``--builtin`` names.
    """
    from hiveloom import ext

    ext.ensure_environment_loaded()
    entries = catalog_mod.CATALOGS.get(kind)
    if entries is None:
        valid = ", ".join(sorted(catalog_mod.CATALOGS))
        _fail(f"unknown catalog kind '{kind}' (valid: {valid})", json_output, ExitCode.SPEC_ERROR)
        return

    if json_output:
        payload = {"ok": True, "kind": kind, "entries": [e.model_dump() for e in entries.values()]}
        _emit_json(payload)
        return

    table = Table(title=f"catalog: {kind}")
    table.add_column("name", style="bold cyan")
    table.add_column("description")
    table.add_column("tags", style="green")
    table.add_column("params", style="yellow")
    table.add_column("source", style="dim")
    for entry in entries.values():
        params = ", ".join(
            f"{p.name}:{p.type}{'*' if p.required else ''}" for p in entry.params
        ) or "-"
        table.add_row(
            entry.name, entry.description, ", ".join(entry.tags) or "-", params, entry.source
        )
    _console.print(table)


@app.command()
def explain(
    path: str = typer.Argument(..., help="Dotted spec path, e.g. context.compaction."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Show field-level docs for a spec path (type, default, description, choices)."""
    with _guard(json_output):
        info = annotate.explain(path)
        if json_output:
            _emit_json({"ok": True, **info})
            return
        _console.print(f"[bold cyan]{info['path']}[/bold cyan]  ([yellow]{info['type']}[/yellow])")
        if info["description"]:
            _console.print(info["description"])
        _console.print(f"required: {info['required']}   default: {info['default']!r}")
        if "choices" in info:
            _console.print(f"choices: {info['choices']}")
        if "fields" in info:
            _console.print("fields:")
            for name, desc in info["fields"].items():
                _console.print(f"  - [cyan]{name}[/cyan]: {desc}")


@app.command()
def models(
    name_or_action: str = typer.Argument(
        "", help="Provider to list, or 'probe' for a model capability probe."
    ),
    target: str = typer.Argument("", help="Harness path when the action is 'probe'."),
    model: str | None = typer.Option(None, "--model", help="Run-only model to probe."),
    probe_provider: str | None = typer.Option(
        None, "--provider", help="Run-only provider to probe."
    ),
    identity: str = typer.Option(
        "warn", "--identity", help="Identity policy: warn, exact, or alias."
    ),
    alias: list[str] = typer.Option([], "--alias", help="Accepted effective-model alias."),
    live: bool = typer.Option(
        False,
        "--live",
        help="Contact the provider for up to two possibly billed model calls.",
    ),
    refresh: bool = typer.Option(False, "--refresh", help="Ignore a valid cached probe."),
    require_compatible: bool = typer.Option(
        False,
        "--require-compatible",
        help="Return a validation error when identity is not accepted.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """List model providers and their known models, pricing, and key status.

    Answers the two questions that block a first run: which provider name goes
    in ``model.provider``, and which environment variable holds its key. An
    ``open`` provider also accepts model ids not listed here (new releases,
    aggregator routes, whatever a local server is serving); a closed one does
    not, so a typo fails validation. Listing and declared probes are free.
    `models probe ... --live` explicitly opts into up to two possibly billed
    provider calls.
    """
    from hiveloom import ext

    if name_or_action == "probe":
        from hiveloom.models.capabilities import (
            probe_model,
            probe_plan,
            require_compatible_probe,
        )
        from hiveloom.runtime.safety import trust as trust_mod
        from hiveloom.spec.loader import load_spec
        from hiveloom.spec.schema import ModelConfig

        with _guard(json_output):
            if not target:
                raise SpecError("models probe requires a harness path")
            if identity not in {"warn", "exact", "alias"}:
                raise SpecError("--identity must be warn, exact, or alias")
            harness_path = Path(target)
            yaml_path = harness_path / "harness.yaml" if harness_path.is_dir() else harness_path
            trust_mod.ensure_trusted(yaml_path.parent, _trust_prompt(json_output))
            spec = load_spec(yaml_path)
            resolved = ModelConfig(
                provider=probe_provider or spec.model.provider,
                id=model or spec.model.id,
                max_tokens=min(spec.model.max_tokens, 128),
                temperature=spec.model.temperature,
            )
            provider_instance = (
                ext.build_provider(resolved.provider, yaml_path.parent) if live else None
            )
            result = probe_model(
                resolved.provider,
                resolved.id,
                provider=provider_instance,
                live=live,
                policy=identity,
                aliases=alias,
                refresh=refresh,
            )
            if require_compatible:
                require_compatible_probe(result)
            payload = {
                "ok": True,
                "plan": probe_plan(live=live).model_dump(mode="json"),
                "probe": result.model_dump(mode="json"),
            }
            if json_output:
                _emit_json(payload)
            else:
                mode = "cached" if result.cached else "live" if result.live else "declared"
                _console.print(
                    f"[green]probe[/green] {resolved.provider}/{resolved.id} ({mode})\n"
                    f"identity: {result.identity.status} "
                    f"({'accepted' if result.identity.accepted else 'rejected'})\n"
                    f"{payload['plan']['note']}"
                )
        return

    if target:
        raise SpecError("a second argument is only valid for `hiveloom models probe`")
    if any((model, probe_provider, alias, live, refresh, require_compatible)) or identity != "warn":
        raise SpecError("probe options require `hiveloom models probe HARNESS`")

    provider = name_or_action

    entries = ext.providers()
    if provider:
        entries = [p for p in entries if p.name == provider]
        if not entries:
            raise SpecError(
                f"unknown model provider '{provider}' "
                f"(available: {', '.join(ext.provider_names())})"
            )

    payload = [
        {
            "name": p.name,
            "label": p.label,
            "api": p.api,
            "base_url": p.base_url,
            "api_key_env": p.api_key_env,
            # Whether the key is *present*, never its value — this output is
            # routinely piped into agents and issue reports.
            "api_key_set": bool(not p.api_key_env or os.environ.get(p.api_key_env)),
            "open_catalog": p.open_catalog,
            "source": p.source,
            "models": [m.model_dump() for m in ext.models_for_provider(p.name)],
        }
        for p in entries
    ]

    if json_output:
        _emit_json({"ok": True, "providers": payload})
        return

    table = Table(title="model providers")
    table.add_column("provider", style="bold cyan")
    table.add_column("key env")
    table.add_column("key", justify="center")
    table.add_column("catalog")
    table.add_column("models")
    for entry in payload:
        key_env = entry["api_key_env"] or "-"
        if not entry["api_key_env"]:
            key_state = "[dim]n/a[/dim]"
        elif entry["api_key_set"]:
            key_state = "[green]set[/green]"
        else:
            key_state = "[red]unset[/red]"
        listed = ", ".join(m["id"] for m in entry["models"]) or "-"
        table.add_row(
            entry["name"],
            key_env,
            key_state,
            "open" if entry["open_catalog"] else "fixed",
            listed,
        )
    _console.print(table)
    if provider and payload:
        entry = payload[0]
        _console.print(f"endpoint: {entry['base_url'] or 'native SDK'}")
        for model in entry["models"]:
            _console.print(
                f"  [cyan]{model['id']}[/cyan]  "
                f"${model['input_cost_per_mtok']}/${model['output_cost_per_mtok']} per Mtok"
            )
    _console.print(
        "[dim]Pricing is list price at release time, used for cost estimation and "
        "budget guardrails. Override in ~/.hiveloom/models.yaml.[/dim]"
    )


@app.command()
def extensions(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """List loaded extensions: packs, user extensions, providers, and load errors.

    Sources are installed packages with a ``hiveloom.extensions`` entry point,
    ``~/.hiveloom/extensions/*.py``, and ``~/.hiveloom/models.yaml``. A broken
    extension never crashes the CLI — its error is reported here.
    """
    from hiveloom import ext

    info = ext.status()
    if json_output:
        _emit_json({"ok": True, **info})
        return

    _console.print(f"providers: {', '.join(info['providers'])}")
    if info["sources"]:
        table = Table(title="loaded extensions")
        table.add_column("source", style="bold cyan")
        table.add_column("registered")
        for src in info["sources"]:
            regs = ", ".join(f"{r['kind']}:{r['name']}" for r in src["registered"]) or "-"
            table.add_row(src["source"], regs)
        _console.print(table)
    else:
        _console.print("no extensions loaded (builtins only)")
    for err in info["errors"]:
        _err_console.print(f"[red]load error[/red] {err['source']}: {err['error']}")


@app.command()
def confinement(
    directory: str | None = typer.Argument(
        None, help="Harness directory. Omit to report this machine's capability alone."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Report how this machine will confine processes a harness spawns.

    The `shell` tool and the `command_succeeds` validator start subprocesses.
    What the spec asks for and what the machine can enforce are different
    questions — a policy of `network: false` is only real where a sandbox
    backend exists. This answers the second question before a run does.

    With no argument it reports the machine alone, against schema defaults. A
    directory that is named must load: answering for a harness that does not
    exist, with defaults it never declared, is worse than saying so.
    """
    from hiveloom.runtime.safety import confine
    from hiveloom.runtime.safety.egress import policy_name
    from hiveloom.spec.loader import harness_path, load_spec
    from hiveloom.spec.schema import ConfinementConfig, EgressConfig

    spec = None
    if directory is None:
        config = ConfinementConfig()
        source = "(no harness named; schema defaults)"
    else:
        try:
            spec = load_spec(harness_path(directory))
        except (SpecError, OSError) as exc:
            _fail(str(exc), json_output, ExitCode.SPEC_ERROR)
        config = spec.confinement
        source = str(harness_path(directory))
    info = confine.describe(config)
    info["provider_egress_policy"] = policy_name(
        spec.egress if spec is not None else EgressConfig(),
        spec.logging.redact if spec is not None else None,
    )
    info["provider_egress_active"] = info["provider_egress_policy"] != "off"
    if spec is not None:
        info["prompt_injection_boundary"] = confine.risk_facts(
            spec, provider_egress_active=info["provider_egress_active"]
        )
    blocked = confine.unavailable_reason(config)
    if json_output:
        _emit_json({"ok": blocked is None, "source": source, "blocked": blocked, **info})
        # A policy this machine cannot honor is a non-zero exit in both output
        # modes: the JSON caller is usually the one gating a deploy on it.
        if blocked:
            raise typer.Exit(ExitCode.SPEC_ERROR)
        return

    _console.print(f"[dim]{source}[/dim]")
    table = Table(title="process confinement")
    table.add_column("property", style="bold cyan")
    table.add_column("value")
    table.add_row("declared mode", info["mode"])
    table.add_row("backend in use", info["backend"])
    table.add_row("filesystem isolated", "yes" if info["filesystem_isolated"] else "no")
    table.add_row("runtime state hidden", "yes" if info["runtime_state_hidden"] else "no")
    table.add_row("network isolated", "yes" if info["network_isolated"] else "no")
    table.add_row("home hidden", "yes" if info["home_hidden"] else "no")
    table.add_row("resource limits", "yes" if info["limits_applied"] else "no")
    table.add_row("provider egress", info["provider_egress_policy"])
    if spec is not None:
        boundary = info["prompt_injection_boundary"]
        table.add_row(
            "safe for untrusted input",
            "yes" if boundary["safe_for_untrusted_input"] else "no",
        )
        if boundary["http_undeclared_hosts_require_approval"]:
            table.add_row("new HTTP hosts", "operator approval required")
    _console.print(table)
    if info["backend"] == "none" and info["mode"] != "off":
        _console.print(
            "[yellow]no OS sandbox on this host[/yellow]: spawned processes get a "
            "scrubbed environment, resource limits and a timeout. That is not "
            "filesystem isolation — the harness's .hiveloom, journal and spill "
            "store stay readable to any command allowed to read files."
        )
    if blocked:
        _err_console.print(f"[red]{blocked}[/red]")
        raise typer.Exit(ExitCode.SPEC_ERROR)


@app.command()
def guide(
    topic: str = typer.Argument(
        "agents",
        help="Topic to print: agents (default), all, a skill or reference name, "
        "or a pointer to one section: 'topic#anchor'.",
    ),
    list_topics: bool = typer.Option(False, "--list", help="List the topics instead."),
    toc: bool = typer.Option(
        False, "--toc", help="List the topic's sections (anchor, title, length) instead."
    ),
    section: str | None = typer.Option(
        None, "--section", help="Print only this section (an anchor from --toc)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Print the agent guidance that ships with the package.

    ``AGENTS.md`` and the lifecycle skills are packaged, so an agent that only
    ran ``pip install hiveloom`` can read the ground rules without a repository
    checkout. Free: this never touches the API.

    Every heading is addressable: ``guide improving --toc`` lists a topic's
    sections and ``guide improving --section <anchor>`` (or the pointer form
    ``guide 'improving#<anchor>'``) prints just that one. Anchors are the
    GitHub heading slugs, so a pointer and a link fragment are the same text.
    """
    from hiveloom import guide as guide_mod

    with _guard(json_output):
        topic, pointed = guide_mod.split_pointer(topic)
        if section is not None and pointed is not None and section.lstrip("#") != pointed:
            raise SpecError("give the section once: either 'topic#anchor' or --section")
        section = section if section is not None else pointed

        if toc:
            sections = guide_mod.list_sections(topic)
            if json_output:
                _emit_json({"ok": True, "topic": topic, "sections": sections})
                return
            for entry in sections:
                indent = "  " * (entry["level"] - 1)
                print(f"{indent}{entry['pointer']}  ({entry['lines']} lines)  {entry['title']}")
            return

        if section is not None:
            found = guide_mod.read_section(topic, section)
            if json_output:
                _emit_json({"ok": True, "topic": topic, **found})
                return
            print(found["markdown"], end="")
            return

        if list_topics:
            topics = guide_mod.list_topics()
            if json_output:
                _emit_json({"ok": True, "topics": topics})
                return
            table = Table(title="guide topics")
            table.add_column("topic", style="bold cyan")
            table.add_column("covers")
            for entry in topics:
                table.add_row(entry["name"], entry["description"])
            _console.print(table)
            return

        text = guide_mod.read_topic(topic)
        if json_output:
            _emit_json({"ok": True, "topic": topic, "markdown": text})
            return
        # Raw markdown, not rendered: the reader is usually an agent piping it
        # into its own context, and rich would reflow and recolour the text.
        print(text)


@app.command()
def validate(
    harness_dir: str = typer.Argument(".", help="Harness directory to validate."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Full validation: spec structure + code-hook import & signatures.

    Run this after constructing a harness. Exit 3 on any problem.
    """
    from hiveloom.runtime.safety import trust as trust_mod

    with _guard(json_output):
        trust_mod.ensure_trusted(harness_dir, _trust_prompt(json_output))
        spec = validate_harness(harness_dir)
        warnings = spec_warnings(spec)
        if json_output:
            _emit_json(
                {"ok": True, "name": spec.name, "message": "harness is valid", "warnings": warnings}
            )
        else:
            _console.print(f"[green]valid[/green] — {spec.name}")
            for warning in warnings:
                _console.print(f"[yellow]warning:[/yellow] {warning}")


@app.command()
def migrate(
    harness_dir: str = typer.Argument(".", help="Harness directory to migrate."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Atomically rewrite a legacy harness document in the current format.

    Renames ``version`` to ``schema_version`` and drops fields a release
    removed (``delegation``). Full validation runs before and after the write,
    with rollback on error. The behavior hash stays the same, except when the
    harness had customised an ``evolution`` list that named a removed field.
    """
    from hiveloom.spec.migrate import migrate_harness

    with _guard(json_output):
        result = migrate_harness(
            harness_dir,
            approve_trust=_trust_prompt(json_output),
        )
        payload = {"ok": True, **result.model_dump(mode="json")}
        if json_output:
            _emit_json(payload)
        elif result.changed:
            changes = [f"removed {name}" for name in result.removed_fields]
            if result.from_field != result.to_field:
                changes.insert(0, f"{result.from_field} -> {result.to_field}")
            _console.print(
                f"[green]migrated[/green] {', '.join(changes)} "
                f"(behavior {result.behavior_hash_after})"
            )
        else:
            _console.print(
                f"[green]already current[/green] — {result.to_field}: "
                f"{result.schema_version}"
            )
