---
name: hiveloom-ship
description: >-
  Package a hiveloom harness into a portable artifact, deploy it (zip or
  Docker), trust foreign harness folders, and close the deploy-anywhere-
  keep-evolving loop by collecting traces back. Use when shipping a harness to
  another machine/CI/production, receiving one from elsewhere, serving one over
  HTTP to a backend, or setting up the run→collect→evolve→redeploy cycle.
  Triggers: "package the harness", "deploy the harness", "hiveloom
  package/trust", "hiveloom serve", "call the harness from my backend",
  "collect traces back".
---

# Shipping a hiveloom harness

A harness folder is portable like a `docker-compose.yml`: it needs the runtime
(`pip install hiveloom`, plus any packs named in `hiveloom.lock`) wherever it
lands.

## Package

```bash
hiveloom package ./h                       # validates, then <name>-<version_hash>.zip
hiveloom package ./h --docker              # + runnable Dockerfile (ENTRYPOINT: hiveloom run . --json)
hiveloom package ./h --docker --runtime-wheel dist/hiveloom-<v>-py3-none-any.whl
                                           # embed a pre-release/private hiveloom wheel
```

Secrets (`.env`) and local run memory (`.hiveloom/`) are always excluded;
`.env.example` documents what the destination must provide. `hiveloom.lock`
records the extension packs the spec uses — install them with the runtime at
the destination, or a run fails naming the missing pack.

## Trust (receiving a harness)

Harness folders carry executable code. Folders built on this machine are
trusted automatically; a **foreign** folder (unzipped artifact, git clone) is
gated before any of its code loads:

```bash
hiveloom trust ./foreign-harness       # interactive machines
hiveloom run ./foreign --approve       # one-shot approval
HIVELOOM_TRUST=always hiveloom run .   # CI (or `never` to refuse)
```

Never blanket-trust on a user's behalf — surface what the folder's hooks do
first (read `tools/`, `validators/`, `hooks/`, `extensions:`).

## Serve over HTTP

`hiveloom serve` is how an application uses a harness. The caller is a backend,
never a browser: the key opens every run.

```bash
hiveloom trust ./h                                   # the server never prompts
HIVELOOM_API_KEY=k hiveloom serve ./h --port 8080

curl -X POST http://localhost:8080/v1/runs \
  -H 'Authorization: Bearer k' -H 'Content-Type: application/json' \
  -d '{"input": "the task input"}'
```

- `status: "success"` means the output passed the harness's validators. Branch
  on `status`, not on the HTTP code: a run that failed its checks still
  completed.
- Input is always literal text. A caller can never read a server file by naming
  its path.
- `serve <project>` serves every harness under `/v1/harnesses/{slug}/…`. A
  server on one harness answers there and at `/v1/…`.
- Several harnesses: give the backend the project address, `POST /v1/messages`. It
  picks the harness from each one's `description`, so write there what the harness
  does and does not do. `GET /v1/requests?status=unrouted` lists what no harness
  could take: read it before you propose a new one (`http-api#the-project-address`).
- Put what the project is for in `project.yaml` as `description`. Requests about
  something else then end as `out_of_scope` and are not on that list
  (`http-api#what-the-project-is-for`).
- A message in plain words is read into the harness's `input_schema`. When `missing` is
  not empty, show the question in `reply` and post the answer with the same
  `session_id` (`http-api#words-become-fields`).
- Messages may be answered in plain words; `kind` says so. Have code that needs data
  send `"expect": "result"` (`http-api#results-and-replies`).
- For a typed caller, declare `input_schema` and an `output_schema` validator,
  then hand over `GET …/openapi.json`.
- Conversations: `sessions` and `messages`. Documents: `files`. Reference
  records: `data/{collection}`, which a confined tool queries at
  `data/<collection>.db`. In a project, `/v1/files` and `/v1/data` hold what every
  harness may read. Long work: `mode: "async"` with a signed
  `callback_url`.
- Have the backend post `outcomes` with `corrected_output` whenever a person or
  a downstream system changes an answer. That is what autopilot improves from.
- Everything else (idempotency, errors, limits, restarts): `http-api`.
- `GET /healthz` answers without the key, for probes.
- Served runs land in the Hive like any other, so they feed evolution too.

## Deploy a project to a cloud server

Only with a server and token the user supplies.

```bash
hiveloom cloud login https://app.example.com --token hl_live_…
hiveloom cloud link --project prj_… --json   # writes project.yaml, pulls what is missing
hiveloom cloud push --json                   # deploys the harnesses whose files changed
hiveloom cloud sync --json                   # uploads journals and outcomes, pulls evolved versions
```

- Exit `4` with a non-empty `conflicts`: a harness changed on both sides and was
  left alone. Show the user both versions; `pull --force` takes the cloud's,
  `push --force` deploys the local one. Do not choose for them.
- `push` also takes the `description` in `project.yaml` along (`described: true`).
- `sync` never deploys local edits. Commit what `pull` and `sync` bring back.
- The account token is only sent to the server the user logged in to, whatever
  `project.yaml` says.

## The deploy-anywhere-keep-evolving loop

The deployment never evolves itself; it only **emits signal**:

1. **Run in prod** (cheap executor model): `hiveloom run . --input FILE --json`.
   Every run appends to the in-folder `.hiveloom/traces/`.
2. **Collect** traces back to a dev/CI box — rsync, a mounted volume, object
   store, git; transport is intentionally left to your tooling. For Docker,
   mount `.hiveloom/traces` to a shared volume so all replicas feed one pool.
3. **Evolve deliberately** there: `hiveloom stats ./h` and `hiveloom evolve
   ./h` ingest the folder's traces on the fly, idempotently by `run_id` — safe
   to re-copy any number of times. (Gates: see the `hiveloom-evolve` skill.)
4. **Redeploy** the bumped folder (`# evolved: N+1`, new version hash).
5. **Judge** with `hiveloom stats ./h` — success/cost/turns **per version
   hash** proves whether the mutation helped. Rollback = revert the folder.

Keep `harness.yaml` + hooks in git (traces are gitignored by `init`);
evolution then produces a clean, reviewable diff.

## Known limits (don't work around silently)

The Hive is single-machine SQLite — many replicas can't write one Hive
concurrently; trace collection is manual; judging is human-in-the-loop.
Details and topologies: `hiveloom guide deploying`.
