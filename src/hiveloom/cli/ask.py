"""Talking to a project: ``ask`` sends one message, ``requests`` lists what nobody took."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from hiveloom.cli._app import _console, _emit_json, _fail, _guard, _trust_prompt, app
from hiveloom.errors import ExitCode, SpecError

_EXIT = {
    "success": ExitCode.OK,
    "verify_failed": ExitCode.VERIFY_FAILED,
    "unrouted": ExitCode.VERIFY_FAILED,
    "out_of_scope": ExitCode.VERIFY_FAILED,
    "guardrail_halt": ExitCode.GUARDRAIL_HALT,
}


@app.command()
def ask(
    words: str = typer.Argument(None, help="The request, in plain words."),
    directory: str = typer.Option(".", "--dir", "-d", help="Project or harness directory."),
    file: list[str] = typer.Option(
        [],
        "--file",
        "-f",
        help="A file to work on, or bucket://<name>/<path> of a connected bucket. Repeat it "
        "for several. A copy of a file from this computer is kept 24 hours.",
    ),
    session: str = typer.Option(
        None, "--session", help="Go on with this conversation (the session_id of an answer)."
    ),
    input_file: str = typer.Option(
        None, "--input-file", help="Typed input as a JSON file, for a harness's input_schema."
    ),
    expect: str = typer.Option(
        "any", "--expect", help="'any': also a reply in plain words. 'result': only a checked one."
    ),
    state_dir: str = typer.Option(
        None, "--state-dir", help="Where sessions and files are kept, as for `serve`."
    ),
    approve: bool = typer.Option(
        False, "--approve", "-a", help="Trust the harness folders without prompting."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Ask a project for something, in plain words. The right harness answers.

    Nobody has to know which harness that is, or its input format: a model picks
    it, the words become its fields, and its checks hold as in ``run``. When a
    field is missing the answer is a question; answer it with ``--session``.

    The same as ``POST /v1/messages`` on ``hiveloom serve``, without a server.
    Exit codes: 0 answered (``kind`` says whether it is a checked ``result`` or
    a ``reply`` in words), 1 not answered (a check failed, nobody does this, or
    the project is not for it), 2 guardrail halt, 3 wrong request, 4 runtime
    error.
    """
    from hiveloom import serve as serve_mod
    from hiveloom.harness.project import resolve_target
    from hiveloom.runtime.safety import trust as trust_mod
    from hiveloom.serve.buckets import is_address
    from hiveloom.serve.errors import ApiError

    with _guard(json_output):
        if expect not in ("result", "any"):
            raise SpecError("--expect must be result or any")
        value = _typed(input_file)
        if not (words or "").strip() and value is None:
            raise SpecError("say what you want, or give --input-file")
        for path in file:
            if not is_address(path) and not Path(path).is_file():
                raise SpecError(f"file not found: {path}")
        for base in resolve_target(directory).harnesses.values():
            if approve:
                trust_mod.record_trust(base)
            trust_mod.ensure_trusted(base, _trust_prompt(json_output))

        def on_step(kind: str, item: Any) -> None:
            if kind == "routed" and not json_output:
                _console.print(f"[dim]-> {item['harness']}[/dim]")

        server = serve_mod.HarnessServer(directory, state_dir=state_dir, listen=False)
        try:
            answer = serve_mod.ask(
                server,
                words,
                input_value=value,
                files=file,
                session_id=session,
                expect=expect,
                on_step=on_step,
            )
        except ApiError as exc:
            code = ExitCode.SPEC_ERROR if exc.status < 500 else ExitCode.RUNTIME_ERROR
            _fail(exc.message, json_output, code)
            return
        finally:
            server.server_close()
        if json_output:
            _emit_json(answer)
        else:
            _show(answer)
        raise typer.Exit(_EXIT.get(answer["status"], ExitCode.RUNTIME_ERROR))


def _typed(path: str | None) -> Any:
    if path is None:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise SpecError(f"input file not found: {path}") from exc
    except ValueError as exc:
        raise SpecError(f"{path} is not valid JSON: {exc}") from exc


def _show(answer: dict[str, Any]) -> None:
    said = answer["reply"]["content"] if answer["reply"] else answer["output"]
    if said:
        _console.print(said, markup=False, highlight=False)
    if not answer["ok"]:
        _console.print(f"[yellow]{answer['status']}[/yellow]")
        if answer["reason"]:
            _console.print(answer["reason"], markup=False, highlight=False)
    kind = {"result": "checked result", "reply": "reply in plain words"}.get(answer["kind"] or "")
    facts = [answer["harness"], kind, f"${answer['cost_usd']:.4f}"]
    if answer["missing"]:
        facts.insert(2, f"needs {', '.join(answer['missing'])}")
    _console.print(f"[dim]{' - '.join(fact for fact in facts if fact)}[/dim]")
    if answer["session_id"] and answer["harness"]:
        _console.print(f"[dim]go on with: --session {answer['session_id']}[/dim]")
    if answer["status"] == "unrouted":
        _console.print("[dim]kept: see `hiveloom requests`[/dim]")


@app.command()
def requests(
    directory: str = typer.Option(".", "--dir", "-d", help="Project directory."),
    status: str = typer.Option(
        "unrouted", "--status", help="Only requests that ended like this, or 'all'."
    ),
    limit: int = typer.Option(50, "--limit", min=1, max=500, help="How many, newest first."),
    state_dir: str = typer.Option(
        None, "--state-dir", help="The --state-dir that `serve` or `ask` was given."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """What a project was asked for that none of its harnesses does.

    Each of these is a harness worth building, or a description worth fixing.
    The text of a request is kept only when nobody took it. ``--status all``
    also lists the answers of the last day. Works while ``serve`` runs.
    """
    from hiveloom.harness.project import load_project
    from hiveloom.serve.router import PROJECT_SLUG
    from hiveloom.serve.stores import peek_requests

    with _guard(json_output):
        project = load_project(directory)
        root = Path(state_dir) / PROJECT_SLUG if state_dir is not None else project.state_dir
        found = peek_requests(root, status=None if status == "all" else status, limit=limit)
        if json_output:
            _emit_json({"ok": True, "project": project.config.project, "requests": found})
            return
        if not found:
            _console.print("none")
        for request in found:
            head = " ".join((request.get("content") or request.get("reason") or "").split())
            _console.print(
                f"[dim]{request['created_at'][:16].replace('T', ' ')}[/dim]  "
                f"[yellow]{request['status']}[/yellow]  "
                f"{request.get('harness') or ''}".rstrip()
            )
            _console.print(f"  {head[:300]}", markup=False, highlight=False)
