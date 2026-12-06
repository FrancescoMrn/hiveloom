# 1.4.0 release readiness

Prepared on 6 December 2026 on `release/1.4.0`. This is release preparation;
no merge to `develop` or `main`, tag, or package publication is performed.

## Release content

The runtime version is 1.4.0. README, packaged agent guidance, task-confinement
and research introductions explain the problem → contract → experiments →
evidence → reviewed improvement cycle. Concepts mode starts from informal
criteria and sample requests, with explicit contract approval. Further
iterations use observed results; improvement is conditional on the evidence.
The 1.4.0 changelog is separated from future unreleased changes.

The README quickstart creates its input and JSON schema explicitly, requires
verification, and uses JSON CLI output. Demo and fixture projects target 1.4.0;
pre-publication instructions use this checkout. No harness YAML was hand-edited.

The branch includes cloud redirect protection (PR #101), absolute/default
runtime-home handling (#102), and OpenAI-compatible streaming with structured
failure kinds (#103, including the earlier streaming/failure-kind branches).
Merge resolution preserves reasoning controls and their run telemetry in both
streaming and one-shot modes. Explicit redirect port zero remains distinct
from a scheme's default port.

Baseline QA exposed a macOS sandbox gap and an RSS-test units error. macOS
now denies shared temporary trees except this invocation's scratch and
workspace. A regression test checks that another process's scratch cannot be
read or overwritten while the private scratch remains usable. Memory tests
convert Darwin bytes and Linux KiB consistently.

## Validation

- Full Python 3.14 suite with branch coverage: 2,068 passed, one platform skip;
  88.37% combined statement/branch coverage (required minimum 85%).
- After the port-zero hardening, 240 focused confinement, spill, cloud,
  streaming, and reasoning tests passed, with one platform skip.
- Supported local matrix passes: Python 3.11 has 2,068 passed / one skip;
  Python 3.12 and 3.13 each have 2,070 passed / one skip (including the two
  subsequently added port-zero regression cases).
- `uv run ruff check .`, `uv lock --check`, and `git diff --check` pass.
- `uv build` builds the 1.4.0 sdist and wheel; metadata is checked with Twine.
- Installed-wheel QA passes all 16 checks: import/version, 22 packaged guides,
  11 demo/fixture validation and dry-runs, memory, journal verification,
  signals, measured evolution, delegation, research, concepts, and promotion.
- Workbench typecheck, frontend tests, production bundle, npm package content
  checks, and installed launcher/UI/API smoke test pass.
- All 155 relative Markdown file links resolve. README, website quickstart,
  and landing-page construction/dry-run snippets execute in isolated folders.

A later Python 3.11 run exposed test isolation in the workbench research tests:
the copilot test requested a stop but returned while its worker was still
running. That worker could load an extension while the next test reset the
registry, causing a duplicate offline-provider registration. The research
fixture now stops and drains workers before its environment is restored, and
the copilot test explicitly waits for shutdown. Diagnostics confirmed a live
worker before the fix and none after it; all 112 workbench tests pass locally
on Python 3.11. Current release checks are on
[PR #106](https://github.com/FrancescoMrn/hiveloom/pull/106/checks).

GitHub CI for implementation commit `7d10b6d`:
[run 47691987613](https://github.com/FrancescoMrn/hiveloom/actions/runs/47691987613).
All seven baseline jobs passed, including Linux Python 3.11–3.13, packaging,
examples, and workbench. The Python 3.12 job recorded 2,071 passing tests and
88.32% coverage. Follow-up CI optimization adds 22 routing checks and keeps
the supported-version matrix, with coverage instrumentation on 3.12 only.

Local validation uses fake providers and isolated state. Live provider QA and
mutable web benchmarks were not rerun: no provider credentials are configured.
Historical benchmark numbers remain identified as prior evidence.
Linux sandbox behavior is covered by the GitHub CI matrix with bubblewrap;
local runs are on macOS. Routine CI now runs once per PR update, with old
updates canceled; direct branch pushes do not duplicate it. Changed paths
select runtime, distribution, and workbench jobs. Unknown paths and diff errors
run all checks; manual and merge-queue runs also select all checks. The
installed-wheel job subsumes separate example validation. See CONTRIBUTING.md
for the policy, including manual checks for branches without a PR.

## Remote branch and PR disposition

Keep only `main`, `develop`, and `release/1.4.0` on `origin`. Before cleanup,
a complete verified bundle was saved locally at
`.git/release-1.4.0-remote-branches.bundle` (Git metadata, not a release artifact).
PR refs and local branches also retain the excluded work.

| PR | Disposition |
|---|---|
| #41 | Equivalent prose-approval work is integrated in `9c495fd`; close as superseded. |
| #77 | Reasoning-control commits are in release history; close as incorporated. |
| #100 | Dependabot targeting of `develop` already matches; close as incorporated. |
| #101 | Merged into this release, with redirect regression tests; close. |
| #102 | Merged into this release, with home-path regression tests; close. |
| #103 | Merged into this release, preserving reasoning controls; close. |
| #76 | Deferred: a separate run-wide deadline/retry-policy feature. Close without merging; preserve the PR and commit `e9264bb`. |
| #105 | Deferred: additional dependency upgrades beyond the tested lockfile. Close without merging; its head `2bfdd8b` is in the local bundle and PR. |

Seven obsolete `origin` branches were removed after the release branch was
pushed. All eight old PRs were closed with disposition comments. The three streaming/failure branches are ancestors of the integrated
#103 head. The Dependabot-target branch's patch is already present.

## Website and publication handoff

Website source is in the sibling `hiveloom-cloud/sites` checkout. It includes
updated landing-page copy, agent-readable content, 1.4.0 preview introduction,
installation, quickstart, release notes, research, demos, and changed reference
contracts. Stable root docs remain pinned to 1.3.0; all 70 frozen snapshot files
are byte-identical. The sync script now preserves all 19 editorial pages as
its documentation promises. Deployment checks the docs before upload and
stamps CSS with a portable implementation on macOS/Linux.

Website validation: 21 preview pages, 1,102 internal references, 14 landing-page
local references; build and version checks pass. Both sites were deployed to
production after the operator supplied Cloudflare access:

- Landing: https://get.hiveloom.cloud/ — deployment
  https://9c08b4ff.hiveloom-site.pages.dev
- Docs: https://docs.hiveloom.cloud/ — deployment
  https://01e6a7f5.docs-hiveloom.pages.dev
- Post-deployment verification: 12 docs routes return HTTP 200 and match the
  local artifact bytes, including stable, preview, historical, raw Markdown,
  version metadata, and agent indexes. The landing page matches its source
  after normalizing the stylesheet content hash. Earlier automated 403
  responses were not reproduced by these live curl checks.
- Preview repository links target `release/1.4.0` instead of older `main`
  content. The deploy script preserves the generated artifact on exit.

Workbench 0.2.0 is published separately on npm; preview-only UI instructions
use the release source. No credentials were committed or printed.

Before publishing:

1. Review the release branch/PR and finish live provider QA with credentials.
2. Merge to `develop`, then `main`, as the release operator intends. Set the
   actual changelog release date and tag `v1.4.0` after CI is green.
3. The tag workflow verifies/builds and creates the GitHub release. Publish to
   PyPI deliberately using the release workflow on that tag with
   `publish_pypi=true`.
4. After publication is verified, reconcile website release wording, snapshot
   1.4.0, update stable/version metadata, and run site checks. Authenticate
   Cloudflare and deploy the stable edition, then verify live routes and
   version metadata. The current production preview already keeps 1.3.0 stable.
