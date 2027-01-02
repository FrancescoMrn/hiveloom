# The link/sync protocol

`hiveloom cloud link` pairs a local harness directory (or a
[project](#projects-optional-additive-extension) of several) with a server, and
`hiveloom cloud sync` (or `--sync` on `hiveloom run`) keeps the two sides
converged. hiveloom needs no server and names none by default: **any server with
`status`, `pull` and `traces` can be linked.** This page is the contract for whoever writes such a server. To use one, see
[Deploying a harness](deploying.md).

Current protocol version: **1**.

## Model

- The **server is the source of truth for the harness artifact** (the YAML
  spec plus its files). Pull overwrites local harness files wholesale.
- The **client is the source of truth for run traces**. Push uploads the
  local `*.jsonl` trace files; the server must be idempotent by `run_id`.
- `sync` = push, then pull.
- Pull never touches `.hiveloom/` (traces and the link config) or `.env*`
  paths — the server's packaged zip must exclude them for the same reason.
- Pull is versioned by an opaque `version_hash`: the client stores the hash
  of its last pull and only downloads again when the server's hash differs.

## Client-side state

`hiveloom cloud link URL TOKEN` writes `<dir>/.hiveloom/cloud.json`:

```json
{
  "base_url": "https://app.example.com",
  "token": "hl_link_…",
  "version_hash": "aaa1111"
}
```

The token is opaque to the client: the `hl_link_` prefix is only an example. It is
sent verbatim on every request as `Authorization: Bearer <token>`.

## Endpoints

All endpoints are rooted at the linked origin and bearer-authenticated. A
`401` from any endpoint means the token was revoked; the client tells the
user to re-link. Other non-2xx statuses surface as errors with up to 300
bytes of the response body as detail.

### `GET /api/link/status`

Returns JSON describing the linked harness:

```json
{
  "slug": "demo-notes",
  "name": "Demo notes",
  "version_hash": "aaa1111",
  "protocol": 1
}
```

- `slug` (required) — directory-safe identifier; used as the default
  directory name at link time.
- `version_hash` (required) — opaque string identifying the current harness
  version. Any change signals the client to pull.
- `protocol` (optional) — the protocol revision the server speaks. Absent
  means `1` (the initial revision, before the field existed). The client
  refuses to proceed on a mismatch with a message telling the user which
  side to upgrade.
- `name` (optional) — human-readable display name.

Extra fields are ignored, so servers may add their own.

### `GET /api/link/pull`

Returns the packaged harness as a zip (`application/zip` body). The archive
must place every file under a single top-level folder (conventionally the
slug); the client strips that folder and extracts the rest into the linked
directory. The zip must not contain `.hiveloom/` or `.env*` entries, and
the client refuses entries whose path would escape the harness directory.

### `POST /api/link/traces`

The client uploads every `*.jsonl` file in the spec's trace directory
(default `./.hiveloom/traces`):

```json
{
  "files": [
    {"name": "run_a.jsonl", "content": "{\"run_id\": \"run_a\"}\n"}
  ]
}
```

The client re-uploads all trace files on every push, so ingestion **must be
idempotent by `run_id`**. Respond with JSON; `run_count` (the number of
runs now known server-side, optional) is echoed back to the user. The
client skips the request entirely when there are no trace files.

### `POST /api/link/outcomes` (optional additive extension)

When local `hiveloom outcome` labels exist for any pushed `run_id`, `push` and
`sync` also POST those labels so remote `autopilot` datasets learn from local
human feedback:

```json
{
  "outcomes": [
    {
      "run_id": "run_a",
      "outcome": "failure",
      "source": "cli",
      "detail": "wrong VAT total",
      "recorded_at": "2026-12-15T10:00:00+00:00"
    }
  ]
}
```

Ingestion must be idempotent by `run_id`. A minimal Protocol `1` server that
does not implement outcomes may respond `404` or `405`; the client treats that
as unsupported without failing `push` or `sync`.

### `POST /api/link/deploy` (optional additive extension)

Used by `hiveloom cloud deploy` (authenticated with the link token of the harness
or the token of `hiveloom cloud login`) to publish a
locally constructed or bootstrapped harness zip and its optional scrubbed
autopilot seed dataset (`contract`, `working`, `regression`):

```json
{
  "name": "invoice-normalizer",
  "slug": "invoice-normalizer",
  "version_hash": "bbb2222",
  "archive_base64": "<base64 zip from package_harness>",
  "dataset": {
    "contract": {"criteria": []},
    "working": [],
    "regression": []
  }
}
```

The server responds with JSON containing `slug`, `version_hash`, and an
optional `link_token`. The client also repeats an optional `url`, `app_url` and
`machine_state` in its result. When `link_token` is returned, the client writes
`.hiveloom/cloud.json` automatically, so `hiveloom cloud sync` works immediately.

## Projects (optional additive extension)

`hiveloom cloud link --project`, `push`, `pull` and `sync` on a
[project](http-api.md#projects-and-slugs) use these endpoints. They are
authenticated with the account token of `hiveloom cloud login`, and a server
that only implements the single-harness endpoints simply answers `404`.

| Endpoint | Answer |
|---|---|
| `GET /api/link/projects` | `{protocol, projects: [{ref, slug, name, url}]}` |
| `GET /api/link/projects/{ref}` | `{protocol, ref, slug, name, url, description, harnesses: [{slug, name, version_hash, evolved}]}`; `version_hash` is null for a harness with nothing deployed. `description` is [what the project is for](http-api.md#what-the-project-is-for); a server that does not use it leaves it out |
| `PATCH /api/link/projects/{ref}` | request `{description}`. Sent by `cloud push` when `project.yaml` has a `description`, the server named one, and they differ |
| `GET /api/link/projects/{ref}/harnesses/{slug}/pull` | the zip, as `/api/link/pull` |
| `POST /api/link/projects/{ref}/harnesses/{slug}/deploy` | as `/api/link/deploy`, plus `base_version_hash` and `force` in the request |
| `POST /api/link/projects/{ref}/harnesses/{slug}/traces` | as `/api/link/traces` |
| `POST /api/link/projects/{ref}/harnesses/{slug}/outcomes` | as `/api/link/outcomes` |

- `{ref}` is `prj_` followed by lowercase letters and digits. `{slug}` is the
  harness's folder name.
- **Deploy conflicts.** `base_version_hash` is the version the client last
  synced (null when unknown). When the active version is neither that one nor
  the one being pushed, the server answers `409` with
  `{"code": "version_conflict", "version_hash": "<active>"}` unless `force` is
  true.
- **Pull conflicts** are the client's job. It records the digest of each file at
  the last sync in `<project>/.hiveloom/cloud.json` and replaces a harness only
  while its files still match; otherwise it reports the conflict and exits `4`.
  A file only the previous version had is removed.
- The client sends its token only to the origin the user logged in to (or named
  with `--url`), never to one that only `project.yaml` names.

## Versioning rules

- The version applies to the whole contract, not per-endpoint.
- Additive changes (new optional response fields, new endpoints) do not bump
  the version; clients ignore unknown fields.
- Breaking changes (removed/renamed fields, changed payload shapes) bump
  `protocol`. A server may serve multiple revisions, but `status` advertises
  exactly one — the one the rest of the endpoints speak.
- The client's supported revision is `hiveloom.cloud.PROTOCOL_VERSION`.

## Trust model — read before linking a third-party server

Linking a server means trusting it with **code execution on your machine**:
pulled harness files can include Python extensions that hiveloom imports
when the spec loads. Treat `hiveloom cloud link` like adding a package
index or a git remote you install from — only link servers you control or
trust, and prefer read-only inspection of the pulled files before serving
a harness from an unfamiliar origin.

Other properties to be aware of:

- The link token is a capability for everything above; anyone holding it
  can read your uploaded traces and ship you harness files. Revoke and
  re-mint on any suspicion.
- Traces can contain whatever your runs contained — prompts, model output,
  tool results. Push sends them to the linked server; don't link a server
  you wouldn't show your traces to.
- The client refuses `http://` origins for non-local hosts unless you pass
  `--allow-insecure-http` at link time, because the bearer token would
  travel in cleartext. `localhost`/`127.0.0.1`/`::1` are exempt for local
  development.
- Zip extraction rejects path-traversal entries, and pull preserves
  `.hiveloom/` and `.env*` — a malicious server still cannot read local
  secrets through this protocol, but it can ship code that does once
  executed. That is the boundary that matters.
