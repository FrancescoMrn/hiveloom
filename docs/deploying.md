# Deploying a harness

A harness is a folder. Copy it anywhere, install hiveloom there, and run it.
Every run writes a journal inside that folder, so the evidence travels with it.

## Deployment topologies

| Where | How | Traces |
|---|---|---|
| **The same machine** | run the folder | already local |
| **An HTTP service** | [`hiveloom serve`](http-api.md) on a harness or a project folder | in each harness, or under `--state-dir` |
| **Docker, one run per container** | `hiveloom package ./h --docker` | mount `.hiveloom/traces` |
| **Docker, HTTP service** | `hiveloom package ./h --docker --serve` | mount a volume at `/state` |
| **A linked server** | `hiveloom cloud link`, `push`, `sync` ([protocol](sync-protocol.md)) | uploaded by `sync` |

Keep `harness.yaml` and its code in git. `init` already ignores the traces, and
each improvement is then a diff you can review or revert.

### Docker

- The image installs the hiveloom version the package locked. Before a release,
  run `uv build` and pass
  `--runtime-wheel dist/hiveloom-<version>-py3-none-any.whl`.
- `.env` and `.hiveloom/` never enter the build context. Pass keys at run time.
- Given a project folder, `--serve` packages every harness into one image.
- An air-gapped image also needs a wheelhouse for third-party packages.

### Running the HTTP service safely

- `GET /healthz` is the probe. `HIVELOOM_API_KEY` requires a key on every other
  route; treat it as a second line and authenticate in your gateway.
- `/state` holds sessions, files, data, journals and run history. Without a
  volume they end with the container.
- The container is the sandbox: no Docker socket, a read-only file system outside
  the harness, and an egress policy.
- A harness improved inside a container is lost with it. Improve it outside and
  deploy again, or mount the folder too.

## Keep it improving

The deployed copy only runs. Improving happens elsewhere, with a stronger model,
and never adds time or cost to a request. ([Autopilot](improving.md#autopilot) is
the exception: it runs in the background, next to the harness.)

```mermaid
flowchart LR
    accTitle: Traces come back, new versions go out
    subgraph production["Production"]
        run["hiveloom run, serve"]
    end
    subgraph yours["Your machine or CI"]
        improve["hiveloom signal, evolve"]
        assess["hiveloom assess: did it help?"]
    end
    run -- "traces" --> improve
    improve -- "new version" --> run
    run -- "traces of the new version" --> assess
```

1. **Collect** `.hiveloom/traces/` with what you already use: rsync, a shared
   volume, object storage. Copying the same traces twice is safe, because runs are
   matched by `run_id`.
2. **Improve**: `hiveloom signal ./h`, then `hiveloom evolve ./h`. Both read the
   traces in the folder. See [Improving a harness](improving.md).
3. **Deploy** the new version of the folder.
4. **Judge** it with `hiveloom assess ./h` and `hiveloom stats ./h`, which report
   per version. To go back, revert the folder in git.

## What is left to you

- **Moving traces.** Only a linked server collects them for you.
- **One database per machine.** The Hive is SQLite, so replicas each keep their
  own. Bring the traces together on one machine to analyze them.
- **Rolling out.** Nothing promotes a version across a fleet of deployments.
