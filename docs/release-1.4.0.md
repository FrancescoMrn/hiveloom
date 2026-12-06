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
- Supported Python 3.11–3.13 matrix: results recorded below when complete.
- `uv run ruff check .`, `uv lock --check`, and `git diff --check` pass.
- `uv build` builds the 1.4.0 sdist and wheel; metadata is checked with Twine.
- Installed-wheel QA passes all 16 checks: import/version, 22 packaged guides,
  11 demo/fixture validation and dry-runs, memory, journal verification,
  signals, measured evolution, delegation, research, concepts, and promotion.
- Workbench typecheck, frontend tests, production bundle, npm package content
  checks, and installed launcher/UI/API smoke test pass.
- All 155 relative Markdown file links resolve. README, website quickstart,
  and landing-page construction/dry-run snippets execute in isolated folders.

Local validation uses fake providers and isolated state. Live provider QA and
mutable web benchmarks were not rerun: no provider credentials are configured.
Historical benchmark numbers remain identified as prior evidence.
Linux sandbox behavior is covered by the GitHub CI matrix with bubblewrap;
local runs are on macOS. CI runs on release and develop pushes as well as PRs.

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

Seven obsolete `origin` branches are removed after the release branch is
pushed. The three streaming/failure branches are ancestors of the integrated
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
local references; build and version checks pass. No deployment was performed:
Wrangler is unauthenticated and no Cloudflare token is configured. Live docs
requests from this environment return HTTP 403; public reachability needs to
be checked with deployment access. Workbench 0.2.0 is published separately on
npm; preview-only UI instructions use the release source.

Before publishing:

1. Review the release branch/PR and finish live provider QA with credentials.
2. Merge to `develop`, then `main`, as the release operator intends. Set the
   actual changelog release date and tag `v1.4.0` after CI is green.
3. The tag workflow verifies/builds and creates the GitHub release. Publish to
   PyPI deliberately using the release workflow on that tag with
   `publish_pypi=true`.
4. After publication is verified, reconcile website release wording, snapshot
   1.4.0, update stable/version metadata, and run site checks. Authenticate
   Cloudflare and deploy, then verify the live routes and version metadata.
   The prepared preview can be deployed earlier while 1.3.0 stays stable.
