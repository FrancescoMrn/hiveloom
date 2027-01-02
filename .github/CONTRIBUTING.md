# Contributing to hiveloom

Thanks for contributing. hiveloom treats a harness as a deployable artifact, so
changes to the runtime, the spec contract, examples, and documentation should
stay aligned.

## Development setup

Requires Python 3.11 or newer. [uv](https://docs.astral.sh/uv/) is the
recommended workflow:

```bash
uv sync --extra dev
uv run pytest --cov --cov-report=term-missing
uv run ruff check .
uv build
```

Use the CLI construction commands when changing a harness. They validate and
roll back invalid mutations:

```bash
uv run hiveloom validate tests/fixtures/harnesses/example-summarizer --json
uv run hiveloom run tests/fixtures/harnesses/example-summarizer --input-file tests/fixtures/harnesses/example-summarizer/notes.txt --dry-run --json
```

The demo harnesses in `harnesses/` are ordinary committed folders, each
originally built through the same `init`/`add`/`set` CLI path a user gets. To
change one, go through the CLI (`hiveloom set`, `add`, `remove` — validated,
rolled back on error) rather than editing its `harness.yaml` by hand; code
assets (tools, validators, the MCP server) are normal files edited in place.

The unit and integration suite uses fake providers and must not need credentials
or network access. Before release, also run the live QA that matches the
provider or transport you changed:

```bash
# Anthropic end-to-end smoke through a real example harness
ANTHROPIC_API_KEY=... HIVELOOM_TRUST=always \
  uv run hiveloom run tests/fixtures/harnesses/example-summarizer --input notes.txt --json

# OpenAI-compatible three-turn/tool-call smoke
HIVELOOM_LIVE_SMOKE=1 uv run python scripts/smoke_openai_compat.py \
  --base-url <url> --api-key-env <ENV_NAME> --model <model-id>

# Live URL drift check and full comparative benchmark
cd evals/article-extractor
uv run python dataset/check_dataset_urls.py
./scripts/run_all_arms.sh
```

Live QA is intentionally separate from CI because it needs credentials, network
access, mutable web pages, or local model servers. Record the command, model,
date, and outcome in the change handoff; never commit its credentials or logs.

## Where code lives

[`docs/architecture.md`](../docs/architecture.md#the-pieces) maps the package.
Three rules keep it readable:

- A new module goes into the subpackage that owns its subject. The top level of
  `src/hiveloom/` is only for what everything else needs.
- When a published module moves, add its old path to `src/hiveloom/_compat.py`.
  Harness folders and extension packs import those names.
- `tests/<area>/` mirrors the package. A helper that two areas share goes in
  `tests/support/`; fixture folders come from `fixture_paths`.

## The workbench UI

```sh
devtools/ui/dev.sh      # http://127.0.0.1:5173
```

A graphical workbench for the build → run → diagnose → fix loop: harnesses with
their measured fitness, a chat pane that shows each run's trace and validator
verdicts, a spec editor backed by the catalog, and run history with full traces.
See [devtools/ui/README.md](../devtools/ui/README.md).

The workbench is published to npm as `hiveloom-workbench`, built from
`devtools/ui/`. It is never part of the `hiveloom` wheel: the framework is what
runs a harness in production, and a deployment has no use for a compiled web
interface. Users reach it with `npx hiveloom-workbench`, or `hiveloom ui`, which
is a wrapper around the same command.

One package carries the compiled UI, the Python API (`server.py` and the copilot
harness), and the Node launcher that starts the API and serves the UI in front
of it. They ship together so a UI/API version mismatch is impossible.

Building needs the Node toolchain (22+), which lives entirely under
`devtools/ui/`.

```sh
scripts/build_workbench.sh            # compiles the frontend and packs the npm tarball
scripts/build_workbench.sh --check    # also installs the tarball and checks UI + API
```

CI runs that same script when a pull request affects the workbench (the `workbench` job), so a
TypeScript error or a wheel that ships no bundle fails the PR rather than the
release.

## Continuous integration

CI runs once per pull-request update, against the proposed merge result.
Branch pushes do not launch a second copy, and a newer update cancels older
work for the same PR. A merge queue or **Actions → CI → Run workflow** runs
all checks; use that manual option to validate a branch without a PR. Direct
pushes to `main`, `develop`, or release branches do not run routine CI, so use
the PR flow or explicitly request a manual run.

The lint job always checks the lockfile, Python style, version wiring, and CI
routing. It selects expensive jobs from the entire PR diff against its base, including
deleted paths. A docs edit on an existing code PR still checks that PR's code. Unknown paths or an unreadable diff run all checks.

| Changes in the PR | Additional checks |
|---|---|
| Runtime, dependency configuration, or CI workflows | Python 3.11–3.13 tests, distribution QA, workbench |
| Tests or demo harnesses | Python tests and installed-wheel example QA |
| Workbench frontend or npm dependencies | Workbench typecheck, frontend tests, bundle and launcher smoke |
| Workbench Python API or copilot code | Python tests and workbench |
| Repository guides, skills, README, or docs | Distribution build, packaged guidance and installed-wheel QA |
| Changelog, contribution policy, or other listed repository metadata | Lint and CI-routing checks |

All supported Python versions still run the full suite when applicable.
Only Python 3.12 collects branch coverage, enforcing the existing 85% minimum;
the other versions check compatibility without coverage instrumentation.
The installed-wheel QA already validates and dry-runs every demo and fixture,
so there is no separate duplicate harness-validation job. Jobs have timeouts
and test runs report the slowest cases to help diagnose future delays.

Release-tag workflows keep their independent verification before building or
publishing. The weekly dependency audit remains separate from routine PR CI.

## Pull requests

- Keep a change focused and add or update tests for behavior changes.
- Update the relevant reference documentation and example harnesses when the
  public spec, CLI, extension API, or deployment artifact changes.
- Run the commands above before opening a pull request.
- Do not commit `.env`, `.token.*`, traces, generated artifacts, or credentials.

## Versioning and releases

The project uses semantic versioning. There is exactly one place to change it:
`__version__` in `src/hiveloom/__init__.py`. `pyproject.toml` declares the
version `dynamic` and hatchling reads it from there, so the distribution can
never be published under a version the runtime disagrees with. Record notable changes in [CHANGELOG.md](../CHANGELOG.md) under an
`[Unreleased]` heading as part of the same pull request. Build release
artifacts with `uv build` and validate a harness package before publishing.

Preparing a release branch does not tag or publish it. The operator merges to
`develop` and then `main`, sets the actual changelog release date, and creates
the matching tag. Release plans and audits belong in the pull request; `docs/`
holds only what describes the current version, one page per subject, listed in
[docs/README.md](../docs/README.md). Remove a plan once it is built.

Participation is governed by the [Code of Conduct](CODE_OF_CONDUCT.md).

Security-sensitive issues should follow [SECURITY.md](SECURITY.md), not be
reported in a public issue.
