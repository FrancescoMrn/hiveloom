"""Hand a harness over: ``package`` and ``hiveloom cloud …``."""

from __future__ import annotations

import os
from typing import Any

import typer

from hiveloom.cli._app import _console, _emit_json, _guard, _trust_prompt, app
from hiveloom.errors import ExitCode, SpecError


@app.command()
def package(
    harness_dir: str = typer.Argument(..., help="Harness or project directory to package."),
    docker: bool = typer.Option(False, "--docker", help="Also emit a Dockerfile."),
    serve: bool = typer.Option(
        False,
        "--serve",
        help="Docker image serves HTTP (`hiveloom serve` on :8080) instead of one-shot run.",
    ),
    runtime_wheel: str | None = typer.Option(
        None,
        "--runtime-wheel",
        help=(
            "Embed this hiveloom .whl in a Docker artifact "
            "(pre-release/private-index deployment)."
        ),
    ),
    output: str | None = typer.Option(None, "--output", "-o", help="Where to write the zip."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Package a harness into a portable <name>-<version_hash>.zip artifact.

    Validates the harness first. Excludes secrets (.env) and local run memory
    (.hiveloom/). ``--docker`` also emits a Dockerfile for a runnable container.
    A project packages all its harnesses together, and ``--docker --serve``
    builds one image that serves every one of them.
    """
    from hiveloom.harness.package import package_harness, package_project
    from hiveloom.harness.project import resolve_target
    from hiveloom.runtime.safety import trust as trust_mod

    with _guard(json_output):
        found = resolve_target(harness_dir)
        for base in found.harnesses.values():
            trust_mod.ensure_trusted(base, _trust_prompt(json_output))
        result = (package_harness if found.single else package_project)(
            harness_dir,
            docker=docker,
            serve=serve,
            output_dir=output,
            runtime_wheel=runtime_wheel,
        )
        if json_output:
            _emit_json({"ok": True, **result})
        else:
            _console.print(
                f"[green]packaged[/green] {result['name']} @ {result['version_hash']} "
                f"→ {result['zip_path']} ({result['files']} files)"
            )
            if result["dockerfile"]:
                _console.print("  wrote Dockerfile")


cloud_app = typer.Typer(
    help="Optional: pair a local folder with a server you name and keep the two in sync."
)
app.add_typer(cloud_app, name="cloud")


_FORCE_HELP = "Overwrite the other side when both changed since the last sync (projects only)."
_CLOUD_TOKEN = typer.Option(None, "--token", help="Account token override (hl_live_…).")
_CLOUD_URL = typer.Option(None, "--url", help="Cloud origin override.")


def _finish_project(result: dict[str, Any], json_output: bool, *, verb: str, items: str) -> None:
    """Print a project push/pull/sync/link and exit 4 when a harness conflicted."""
    conflicts = result["conflicts"]
    if json_output:
        extra = {"error": "some harnesses changed on both sides"} if conflicts else {}
        _emit_json({"ok": not conflicts, **extra, **result})
    else:
        if result.get("uploaded"):
            _console.print(f"[green]uploaded[/green] {result['uploaded']} trace file(s)")
        for item in result[items]:
            _console.print(f"[green]{verb}[/green] {item['slug']} @ {item['version_hash']}")
        if result.get("described"):
            _console.print("[green]updated[/green] what the project is for")
        if result["unchanged"]:
            _console.print(f"up to date: {', '.join(result['unchanged'])}")
        for item in conflicts:
            _console.print(f"[yellow]skipped[/yellow] {item['slug']}: {item['reason']}")
        if conflicts:
            _console.print(
                "Commit or copy your version first; then `hiveloom cloud pull --force` takes the "
                "cloud's and `hiveloom cloud push --force` deploys yours."
            )
    if conflicts:
        raise typer.Exit(ExitCode.RUNTIME_ERROR)


@cloud_app.command("link")
def cloud_link(
    url: str | None = typer.Argument(
        None,
        help=(
            "The server origin, e.g. https://app.example.com: any server that "
            "implements docs/sync-protocol.md."
        ),
    ),
    token: str | None = typer.Argument(
        None, help="The harness's link token (hl_link_…) from the web UI."
    ),
    project: str | None = typer.Option(
        None,
        "--project",
        help="Link a whole project instead: its prj_… reference or slug (after `cloud login`).",
    ),
    directory: str | None = typer.Option(
        None,
        "--dir",
        help="Target directory (default: the harness slug; with --project, ./hiveloom).",
    ),
    allow_insecure_http: bool = typer.Option(
        False,
        "--allow-insecure-http",
        help="Allow sending the token over plain HTTP to a non-local host.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Pair a project folder, or one harness folder, with a server and pull it.

    ``hiveloom cloud link --project prj_…`` uses the account from ``cloud
    login`` and writes the reference to ``project.yaml``. ``hiveloom cloud link
    URL TOKEN`` pairs a single harness.
    """
    from hiveloom import cloud as cloud_mod

    with _guard(json_output):
        if project is not None:
            from hiveloom.cloud import project as cloud_project

            result = cloud_project.link_project(
                project,
                directory,
                base_url=url,
                token=token,
                allow_insecure_http=allow_insecure_http,
            )
            if not json_output:
                _console.print(
                    f"[green]linked[/green] {result['dir']} → {result['project_ref']}"
                )
            _finish_project(result, json_output, verb="pulled", items="pulled")
            return
        if url is None or token is None:
            raise SpecError("pass --project <project_ref>, or URL and TOKEN for a single harness")
        result = cloud_mod.link_harness(
            url, token, directory, allow_insecure_http=allow_insecure_http
        )
        if json_output:
            _emit_json({"ok": True, **result})
        else:
            _console.print(
                f"[green]linked[/green] {result['dir']} → {result['slug']} "
                f"@ {result['version_hash']}"
            )


@cloud_app.command("pull")
def cloud_pull(
    harness_dir: str = typer.Argument(".", help="Linked project or harness directory."),
    force: bool = typer.Option(False, "--force", help=_FORCE_HELP),
    url: str | None = _CLOUD_URL,
    token: str | None = _CLOUD_TOKEN,
    allow_insecure_http: bool = typer.Option(
        False, "--allow-insecure-http", help="Allow plain HTTP to a non-local host."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Fetch the harness versions that moved in the cloud, such as evolved ones.

    In a project, a harness you changed locally since the last sync is left
    alone and reported (exit 4) unless ``--force`` is given.
    """
    from hiveloom import cloud as cloud_mod
    from hiveloom.cloud import project as cloud_project

    with _guard(json_output):
        scope = cloud_project.scope_for(harness_dir)
        if scope is not None:
            result = cloud_project.pull_project(
                scope, force=force, base_url=url, token=token,
                allow_insecure_http=allow_insecure_http,
            )
            _finish_project(result, json_output, verb="pulled", items="pulled")
            return
        result = cloud_mod.pull(harness_dir)
        if json_output:
            _emit_json({"ok": True, **result})
        elif result["changed"]:
            _console.print(f"[green]pulled[/green] @ {result['version_hash']}")
        else:
            _console.print(f"already up to date @ {result['version_hash']}")


@cloud_app.command("push")
def cloud_push(
    harness_dir: str = typer.Argument(".", help="Linked project or harness directory."),
    force: bool = typer.Option(False, "--force", help=_FORCE_HELP),
    include_dataset: bool = typer.Option(
        True,
        "--dataset/--no-dataset",
        help="In a project: include scrubbed autopilot contract and seed cases when present.",
    ),
    url: str | None = _CLOUD_URL,
    token: str | None = _CLOUD_TOKEN,
    allow_insecure_http: bool = typer.Option(
        False, "--allow-insecure-http", help="Allow plain HTTP to a non-local host."
    ),
    approve: bool = typer.Option(False, "--approve", help="Trust local code hooks."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Deploy a project's changed harnesses; for a single linked harness, upload its traces.

    In a project this is ``cloud deploy``: only harnesses whose files changed
    since the last sync are sent, and one that also changed in the cloud is
    reported (exit 4) unless ``--force`` is given.
    """
    from hiveloom import cloud as cloud_mod
    from hiveloom.cloud import project as cloud_project

    with _guard(json_output):
        scope = cloud_project.scope_for(harness_dir)
        if scope is not None:
            result = cloud_project.push_project(
                scope, force=force, include_dataset=include_dataset, base_url=url, token=token,
                allow_insecure_http=allow_insecure_http,
                approve_trust=(lambda _p: True) if approve else _trust_prompt(json_output),
            )
            _finish_project(result, json_output, verb="deployed", items="deployed")
            return
        result = cloud_mod.push(harness_dir)
        if json_output:
            _emit_json({"ok": True, **result})
        else:
            _console.print(
                f"[green]pushed[/green] {result['uploaded']} trace file(s), "
                f"{result['run_count']} run(s)"
            )


@cloud_app.command("sync")
def cloud_sync(
    harness_dir: str = typer.Argument(".", help="Linked project or harness directory."),
    force: bool = typer.Option(False, "--force", help=_FORCE_HELP),
    url: str | None = _CLOUD_URL,
    token: str | None = _CLOUD_TOKEN,
    allow_insecure_http: bool = typer.Option(
        False, "--allow-insecure-http", help="Allow plain HTTP to a non-local host."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Push local traces and outcome labels, then pull the latest versions.

    Never deploys local edits: that is ``cloud push`` on a project.
    """
    from hiveloom import cloud as cloud_mod
    from hiveloom.cloud import project as cloud_project

    with _guard(json_output):
        scope = cloud_project.scope_for(harness_dir)
        if scope is not None:
            result = cloud_project.sync_project(
                scope, force=force, base_url=url, token=token,
                allow_insecure_http=allow_insecure_http,
            )
            _finish_project(result, json_output, verb="pulled", items="pulled")
            return
        result = cloud_mod.sync(harness_dir)
        if json_output:
            _emit_json({"ok": True, **result})
        else:
            _console.print(
                f"[green]synced[/green] pushed {result['uploaded']} trace file(s); "
                + (
                    f"pulled @ {result['version_hash']}"
                    if result["changed"]
                    else f"already up to date @ {result['version_hash']}"
                )
            )


@cloud_app.command("login")
def cloud_login(
    url: str | None = typer.Argument(
        None,
        help="The server origin, e.g. https://app.example.com; defaults to HIVELOOM_CLOUD_URL.",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        help="Account token (hl_live_…); defaults to HIVELOOM_CLOUD_TOKEN env var.",
    ),
    allow_insecure_http: bool = typer.Option(
        False,
        "--allow-insecure-http",
        help="Allow storing plain HTTP origin for non-local development servers.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Save your account token for a server, for every `hiveloom cloud` command."""
    from hiveloom import cloud as cloud_mod

    with _guard(json_output):
        resolved_token = (token or os.environ.get("HIVELOOM_CLOUD_TOKEN") or "").strip()
        if not resolved_token:
            raise SpecError("pass --token or set HIVELOOM_CLOUD_TOKEN")
        resolved_url = (url or os.environ.get("HIVELOOM_CLOUD_URL") or "").strip()
        if not resolved_url:
            raise SpecError("name the server: hiveloom cloud login https://… --token …")
        result = cloud_mod.save_auth(
            resolved_url, resolved_token, allow_insecure_http=allow_insecure_http
        )
        if json_output:
            _emit_json({"ok": True, **result})
        else:
            _console.print(f"[green]logged in[/green] to {result['base_url']}")


@cloud_app.command("logout")
def cloud_logout(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Remove the stored account token."""
    from hiveloom import cloud as cloud_mod

    with _guard(json_output):
        removed = cloud_mod.clear_auth()
        if json_output:
            _emit_json({"ok": True, "removed": removed})
        else:
            _console.print("logged out" if removed else "no stored cloud credentials")


@cloud_app.command("deploy")
def cloud_deploy(
    harness_dir: str = typer.Argument(".", help="Local project or harness directory to deploy."),
    url: str | None = typer.Option(
        None, "--url", help="Cloud origin override (defaults to linked server or login)."
    ),
    token: str | None = typer.Option(
        None, "--token", help="Bearer token override (hl_live_… or hl_link_…)."
    ),
    slug: str | None = typer.Option(None, "--slug", help="Remote harness slug override."),
    include_dataset: bool = typer.Option(
        True,
        "--dataset/--no-dataset",
        help="Include scrubbed autopilot contract and seed cases when present.",
    ),
    force: bool = typer.Option(False, "--force", help=_FORCE_HELP),
    allow_insecure_http: bool = typer.Option(
        False, "--allow-insecure-http", help="Allow plain HTTP to a non-local host."
    ),
    approve: bool = typer.Option(False, "--approve", help="Trust local code hooks."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Package and deploy a project, or one harness, to the server you logged in to.

    For a linked project this is ``cloud push``.
    """
    from hiveloom import cloud as cloud_mod
    from hiveloom.cloud import project as cloud_project

    with _guard(json_output):
        scope = cloud_project.scope_for(harness_dir)
        if scope is not None:
            if slug:
                raise SpecError("--slug is for a harness on its own; a project uses folder names")
            cloud_push(
                harness_dir, force=force, include_dataset=include_dataset, url=url, token=token,
                allow_insecure_http=allow_insecure_http, approve=approve, json_output=json_output,
            )
            return
        approval = (lambda _p: True) if approve else _trust_prompt(json_output)
        result = cloud_mod.deploy_harness(
            harness_dir,
            base_url=url,
            token=token,
            slug=slug,
            include_dataset=include_dataset,
            allow_insecure_http=allow_insecure_http,
            approve_trust=approval,
        )
        if json_output:
            _emit_json({"ok": True, **result})
        else:
            _console.print(
                f"[green]deployed[/green] {result['slug']} @ {result['version_hash']} "
                f"→ {result['base_url']}"
            )
