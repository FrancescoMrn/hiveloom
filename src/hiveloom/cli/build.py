"""Build a harness step by step: ``init``, ``set``, ``add …`` and ``remove``."""

from __future__ import annotations

from typing import Any

import typer

from hiveloom.cli._app import _added, _console, _emit_json, _guard, add_app, app
from hiveloom.errors import SpecError
from hiveloom.harness import construct


@app.command()
def init(
    directory: str = typer.Argument(
        ..., help="Directory to create the harness in, e.g. hiveloom/harnesses/<slug>."
    ),
    name: str = typer.Option(None, "--name", help="Harness name."),
    task: str = typer.Option(None, "--task", help="One-line task description."),
    project: str = typer.Option(
        None, "--project", help="Create an empty project with this name instead of a harness."
    ),
    description: str = typer.Option(
        None, "--description", help="With --project: what the project is for, in a sentence."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Create a minimal, valid harness skeleton, or a project to hold several.

    A path written as ``hiveloom/harnesses/<slug>`` also creates the project
    around it (``hiveloom/project.yaml``) when there is none. A project's
    ``--description`` (in ``project.yaml``, to edit later) lets it refuse
    requests that have no place in it. Next: inspect
    ``catalog`` and ``schema --annotated``, then ``add``/``set``.
    """
    from hiveloom.harness import project as project_mod

    with _guard(json_output):
        if project is not None:
            if name is not None or task is not None:
                raise SpecError("--project creates an empty project; drop --name and --task")
            created = project_mod.init_project(directory, project, description or "")
            if json_output:
                _emit_json(
                    {
                        "ok": True,
                        "directory": directory,
                        "project": created.config.project,
                        "description": created.config.description,
                        "harnesses_dir": str(created.harnesses_dir),
                    }
                )
            else:
                _console.print(
                    f"[green]initialized[/green] project '{created.config.project}' in {directory}"
                )
            return
        if description is not None:
            raise SpecError(
                "--description goes with --project; for a harness: "
                "hiveloom set description \"...\" -d <harness>"
            )
        if name is None or task is None:
            raise SpecError("a harness needs --name and --task (or pass --project <name>)")
        owner = project_mod.ensure_project_for(directory)
        spec = construct.init_harness(directory, name=name, task=task)
        if json_output:
            _emit_json(
                {
                    "ok": True,
                    "directory": directory,
                    "name": spec.name,
                    **({"project": owner.config.project} if owner else {}),
                }
            )
        else:
            _console.print(f"[green]initialized[/green] harness '{spec.name}' in {directory}")


@app.command("set")
def set_cmd(
    path: str = typer.Argument(
        ..., help="Dotted field path, e.g. loop.max_turns or guardrails.0.value."
    ),
    value: str | None = typer.Argument(None, help="Value (parsed as a YAML scalar)."),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    file: str | None = typer.Option(None, "--file", help="Read the value from this file."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Set a scalar/object field. Validated and rolled back on error.

    Examples: ``hiveloom set loop.max_turns 30`` /
    ``hiveloom set system_prompt --file prompt.txt`` /
    ``hiveloom set model openai/gpt-4.1-mini`` /
    ``hiveloom set guardrails.0.value 0.05`` (a numeric segment indexes an
    existing list item — read-modify-write only, no appending via ``set``).

    A plain ``str`` schema field (e.g. ``system_prompt``) keeps the value
    exactly as typed instead of parsing it as YAML, so text containing
    ``": "`` or similar doesn't get misread as a mapping; use ``--file`` when
    that heuristic can't tell (or for anything long/multi-line).

    ``set model provider/model-id`` is the way to switch labs: provider and id
    validate against each other, so they must change in one commit.
    """
    with _guard(json_output):
        if value is None and file is None:
            raise SpecError("provide a VALUE argument or --file")
        if path == "model" and file is None:
            spec = construct.set_model(directory, value)
            if json_output:
                _emit_json(
                    {"ok": True, "path": path,
                     "provider": spec.model.provider, "id": spec.model.id}
                )
            else:
                _console.print(
                    f"[green]set[/green] model {spec.model.provider}/{spec.model.id}"
                )
            return
        construct.set_field(directory, path, value=value, file=file)
        if json_output:
            _emit_json({"ok": True, "path": path})
        else:
            _console.print(f"[green]set[/green] {path}")


@add_app.command("tool")
def add_tool_cmd(
    builtin: str | None = typer.Option(None, "--builtin", help="Builtin tool name."),
    code: str | None = typer.Option(None, "--code", help="Code hook path.py:function."),
    description: str | None = typer.Option(None, "--description", help="Tool description."),
    confined: bool = typer.Option(
        False,
        "--confined",
        help="Run a --code tool in an OS-confined subprocess (scrubbed env, no network).",
    ),
    host: list[str] = typer.Option(
        [],
        "--host",
        help="Pre-approve an http_get hostname (repeatable; other hosts prompt at run time).",
    ),
    param: list[str] = typer.Option(
        [],
        "--param",
        help=(
            "Builtin parameter as name=value, value parsed as YAML (repeatable). "
            "See `hiveloom catalog tools` for each builtin's parameters, e.g. "
            "--param 'commands=[\"grep app.log\"]'."
        ),
    ),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Add a tool. ``--code`` scaffolds a stub file if it does not exist."""
    with _guard(json_output):
        construct.add_tool(
            directory,
            builtin=builtin,
            code=code,
            description=description,
            hosts=host or None,
            confined=confined,
            **_parse_params(param),
        )
        _added(json_output, "tool", builtin or code)


@add_app.command("validator")
def add_validator_cmd(
    builtin: str | None = typer.Option(None, "--builtin", help="Builtin validator name."),
    code: str | None = typer.Option(None, "--code", help="Code hook path.py:function."),
    description: str | None = typer.Option(None, "--description", help="Optional note."),
    schema_file: str | None = typer.Option(None, "--schema-file", help="For output_schema."),
    pattern: str | None = typer.Option(None, "--pattern", help="For regex_match."),
    path: str | None = typer.Option(None, "--path", help="For file_exists."),
    command: str | None = typer.Option(None, "--command", help="For command_succeeds."),
    output_path: str | None = typer.Option(
        None, "--output-path", help="JSON output selector for grounded_references."
    ),
    evidence_path: list[str] | None = typer.Option(
        None,
        "--evidence-path",
        help="Repeat TOOL=JSON_PATH selectors for grounded_references.",
    ),
    normalize: str | None = typer.Option(
        None, "--normalize", help="Reference normalization for grounded_references."
    ),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Add a verifier. ``--code`` scaffolds a stub file if it does not exist."""
    with _guard(json_output):
        evidence_paths = None
        if evidence_path:
            evidence_paths = []
            for selector in evidence_path:
                if "=" not in selector:
                    raise SpecError(
                        "--evidence-path must use TOOL=JSON_PATH, for example "
                        "search=$.candidates[*].id"
                    )
                tool, json_path = selector.split("=", 1)
                if not tool.strip() or not json_path.strip():
                    raise SpecError("--evidence-path tool and JSON path must not be empty")
                evidence_paths.append({"tool": tool, "path": json_path})
        construct.add_validator(
            directory,
            builtin=builtin,
            code=code,
            description=description,
            schema_file=schema_file,
            pattern=pattern,
            path=path,
            command=command,
            output_path=output_path,
            evidence_paths=evidence_paths,
            normalize=normalize,
        )
        _added(json_output, "validator", builtin or code)


@add_app.command("guardrail")
def add_guardrail_cmd(
    builtin: str = typer.Option(..., "--builtin", help="Builtin guardrail name."),
    value: str | None = typer.Option(None, "--value", help="Value (YAML scalar)."),
    pattern: str | None = typer.Option(None, "--pattern", help="For regex_output_filter."),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Add a builtin guardrail. Guardrails are frozen from evolution by design."""
    import yaml

    with _guard(json_output):
        parsed_value = yaml.safe_load(value) if value is not None else None
        before = construct.find_guardrails(directory, builtin)
        construct.add_guardrail(directory, builtin=builtin, value=parsed_value, pattern=pattern)
        after = construct.find_guardrails(directory, builtin)
        if len(after) > len(before):
            _added(json_output, "guardrail", builtin)
        else:
            _replaced(json_output, "guardrail", builtin, before, after[0])


@add_app.command("hook")
def add_hook_cmd(
    on: str = typer.Option(
        ..., "--on", help="Lifecycle event (see hiveloom.runtime.events.EVENTS)."
    ),
    builtin: str | None = typer.Option(None, "--builtin", help="Registered hook name."),
    code: str | None = typer.Option(None, "--code", help="Code hook path.py:function."),
    description: str | None = typer.Option(None, "--description", help="Optional note."),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Attach an event hook. ``--code`` scaffolds a stub file if it does not exist."""
    with _guard(json_output):
        construct.add_hook(directory, on=on, builtin=builtin, code=code, description=description)
        _added(json_output, "hook", f"{on}:{builtin or code}")


@add_app.command("skill")
def add_skill_cmd(
    name: str = typer.Argument(..., help="Skill name (becomes skills/<name>/SKILL.md)."),
    description: str = typer.Option(..., "--description", help="One-line skill description."),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Add a skill: scaffolds SKILL.md and lists it in the spec.

    Only the name + description enter the system prompt; the model reads the
    full skill on demand (pair with the file_read tool).
    """
    with _guard(json_output):
        construct.add_skill(directory, name=name, description=description)
        _added(json_output, "skill", name)


@add_app.command("playbook")
def add_playbook_cmd(
    name: str = typer.Argument(..., help="Mode name; what switch_playbook takes."),
    description: str = typer.Option(
        ..., "--description", help="What this mode is for (selection guidance for the model)."
    ),
    prompt: str | None = typer.Option(
        None, "--prompt", help="Prompt fragment path (default: playbooks/<name>.md)."
    ),
    tools: str | None = typer.Option(
        None, "--tools", help="Comma-separated tool names active in this mode."
    ),
    model: str | None = typer.Option(
        None, "--model", help="Model id to execute with while this mode is active."
    ),
    model_provider: str | None = typer.Option(
        None, "--model-provider", help="Provider serving --model (default: the harness's)."
    ),
    on_enter: str | None = typer.Option(
        None, "--on-enter", help="Entry hook 'path.py:function' (scaffolded; frozen)."
    ),
    on_exit: str | None = typer.Option(
        None, "--on-exit", help="Exit hook 'path.py:function' (scaffolded; frozen)."
    ),
    entry: bool = typer.Option(False, "--entry", help="Start runs in this playbook."),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Add a playbook: a named mode the run can switch between.

    Scaffolds the prompt fragment (and any hooks) and lists the mode in the
    spec. Declaring any playbook auto-adds the ``switch_playbook`` tool.

    ``--tools`` narrows what the mode may use — that narrowing is what makes a
    mode a mode. ``--model`` gives it its own executor, so one harness can
    profile on a cheap model and decide on an expensive one. Both ``--model``
    and the hook options are frozen from evolution.
    """
    with _guard(json_output):
        construct.add_playbook(
            directory,
            name=name,
            description=description,
            prompt=prompt,
            tools=[t.strip() for t in tools.split(",") if t.strip()] if tools else None,
            model=model,
            model_provider=model_provider,
            on_enter=on_enter,
            on_exit=on_exit,
            entry=entry,
        )
        _added(json_output, "playbook", name)


@add_app.command("mcp-server")
def add_mcp_server_cmd(
    name: str = typer.Option(
        ..., "--name", help="Server name; becomes the mcp__<name>__<tool> prefix."
    ),
    stdio_command: str | None = typer.Option(
        None, "--stdio-command", help="Executable to launch (stdio transport)."
    ),
    stdio_arg: list[str] = typer.Option(
        [], "--stdio-arg", help="Argument for --stdio-command (repeatable)."
    ),
    env: list[str] = typer.Option(
        [], "--env", help="Literal env var as KEY=VALUE (repeatable, stdio only)."
    ),
    env_from_host: list[str] = typer.Option(
        [],
        "--env-from-host",
        help="Env var resolved from the host as TARGET=HOST_VAR (repeatable, stdio only).",
    ),
    cwd: str | None = typer.Option(
        None, "--cwd", help="Subprocess working dir, relative to the harness (stdio only)."
    ),
    url: str | None = typer.Option(
        None, "--url", help="Streamable HTTP endpoint (http transport)."
    ),
    header: list[str] = typer.Option(
        [], "--header", help="Literal HTTP header as 'Name: value' (repeatable, http only)."
    ),
    header_env: list[str] = typer.Option(
        [],
        "--header-env",
        help="HTTP header resolved from the host as Name=HOST_VAR (repeatable, http only).",
    ),
    tool: list[str] = typer.Option(
        [], "--tool", help="Allowlist a remote tool name (repeatable; omit to expose all)."
    ),
    deferred: bool = typer.Option(
        False, "--deferred", help="Register discovered tools inactive until search_tools."
    ),
    timeout_seconds: float | None = typer.Option(
        None,
        "--timeout-seconds",
        help=(
            "Timeout for connect/initialize and each tool call (default 30s; "
            "must be > 0 and <= 600). Raise it for a slower tool."
        ),
    ),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Add an MCP server. Exactly one of --stdio-command / --url.

    Makes no live connection — a typo in the command or URL only surfaces at
    ``run``/``dry-run``/``mcp list-tools``.
    """
    with _guard(json_output):
        construct.add_mcp_server(
            directory,
            name=name,
            stdio_command=stdio_command,
            stdio_args=stdio_arg or None,
            stdio_env=_parse_kv_pairs(env, "--env") or None,
            stdio_env_from_host=_parse_kv_pairs(env_from_host, "--env-from-host") or None,
            stdio_cwd=cwd,
            url=url,
            headers=_parse_header_pairs(header) or None,
            header_env=_parse_kv_pairs(header_env, "--header-env") or None,
            tools=tool or None,
            deferred=deferred,
            timeout_seconds=timeout_seconds,
        )
        _added(json_output, "mcp-server", name)


@app.command()
def remove(
    target: str = typer.Argument(
        ...,
        help=(
            "Builtin name, code ref, or dotted (optionally indexed, e.g. "
            "guardrails.0) field path."
        ),
    ),
    directory: str = typer.Option(".", "--dir", "-d", help="Harness directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Remove a tool/guardrail/validator by identifier, or delete a field path."""
    with _guard(json_output):
        construct.remove_item(directory, target)
        if json_output:
            _emit_json({"ok": True, "removed": target})
        else:
            _console.print(f"[green]removed[/green] {target}")


def _parse_params(pairs: list[str]) -> dict[str, Any]:
    """Parse repeated ``--param name=value`` flags into builtin parameters.

    The value is read as YAML, matching ``set``: ``limit=5`` is an int and
    ``commands=["grep app.log"]`` is a list. Names are validated against the
    catalog when the spec is committed, so a typo is rejected there with the
    builtin's allowed parameter names.
    """
    import yaml

    parsed: dict[str, Any] = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        name = name.strip()
        if not sep or not name:
            raise SpecError(f"--param expects name=value (got {pair!r})")
        if name in parsed:
            raise SpecError(f"--param {name} given more than once")
        parsed[name] = yaml.safe_load(value)
    return parsed


def _replaced(
    json_output: bool,
    kind: str,
    ident: str | None,
    before: list[dict[str, Any]],
    after: dict[str, Any],
) -> None:
    """Report an add that superseded ``before`` (one or more existing entries)."""
    if json_output:
        _emit_json({"ok": True, "replaced": kind, "ref": ident, "before": before, "after": after})
    elif before == [after]:
        _console.print(f"[green]unchanged[/green] {kind} {ident} — already present")
    else:
        was = " and ".join(_terse(entry) for entry in before)
        _console.print(f"[green]replaced[/green] {kind} {ident} — was {was}")


def _terse(entry: dict[str, Any]) -> str:
    """Render a guardrail entry's params (everything but its name) for a message."""
    params = {k: v for k, v in entry.items() if k != "builtin"}
    return ", ".join(f"{k}={v}" for k, v in params.items()) or "no params"


def _parse_kv_pairs(values: list[str], flag: str) -> dict[str, str]:
    """Parse repeated ``KEY=VALUE`` option values into a dict."""
    result: dict[str, str] = {}
    for raw in values:
        key, sep, value = raw.partition("=")
        if not sep or not key:
            raise SpecError(f"{flag} expects KEY=VALUE (got {raw!r})")
        result[key] = value
    return result


def _parse_header_pairs(values: list[str]) -> dict[str, str]:
    """Parse repeated ``Name: value`` option values into a dict."""
    result: dict[str, str] = {}
    for raw in values:
        name, sep, value = raw.partition(":")
        name, value = name.strip(), value.strip()
        if not sep or not name:
            raise SpecError(f"--header expects 'Name: value' (got {raw!r})")
        result[name] = value
    return result
