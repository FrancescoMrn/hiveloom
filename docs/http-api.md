# The HTTP API of `hiveloom serve`

`hiveloom serve` turns a harness, or a project of several, into the API an
application's backend calls. The same routes answer on a laptop, in a
container built by `hiveloom package --docker --serve`, and on a server that
hosts projects, so moving between them changes a base URL and a key.

```bash
hiveloom trust ./hiveloom/harnesses/invoices      # the server never prompts
HIVELOOM_API_KEY=k hiveloom serve ./hiveloom --port 8080
```

`GET /v1/harnesses/{slug}/openapi.json` describes the routes below for one
harness, with its own input and output schemas filled in. Generate a client
from it.

## Projects and slugs

A project is a folder in your application's repository:

```
hiveloom/
  project.yaml
  harnesses/
    invoices/harness.yaml      → /v1/harnesses/invoices/…
    support/harness.yaml       → /v1/harnesses/support/…
```

`hiveloom init hiveloom/harnesses/invoices --name … --task …` (and `bootstrap`
or `generate` with `-o` the same path) creates `project.yaml` when it is
missing. `hiveloom init <folder> --project <name> --description "…"` creates an
empty one.

| `project.yaml` field | Default | Meaning |
|---|---|---|
| `project` | required | project slug |
| `description` | unset | [what the project is for](#what-the-project-is-for), in a sentence or two, 2,000 characters at most |
| `harnesses_dir` | `./harnesses` | folder with one folder per harness; the folder name is the slug |
| `serve.port` | `8080` | used when `--port` is not given |
| `serve.cors_origins` | `[]` | browser origins allowed to call the API |
| `router.model`, `router.provider` | unset | the model that picks a harness for [the project address](#the-project-address); unset, the one most harnesses of the project use |
| `buckets.<name>` | none | [a folder of an S3 bucket](#files-that-stay-in-your-bucket): `url`, `region`, `endpoint_url` |
| `cloud.url`, `cloud.project_ref` | unset | only for a project linked to a server; written by `hiveloom cloud link --project` |

A server started on one harness folder also answers without the
`/harnesses/{slug}` part: `POST /v1/runs`. Its slug is the folder name inside a
project and the harness name elsewhere. Outside `/v1`, the original
`POST /runs`, `/runs/{id}/…` and `/traces/{id}` still work.

Harnesses in one project share a Python process: when two register the same
extension name, the server refuses to start and names the one it could not load.

## Authentication and browsers

- `HIVELOOM_API_KEY` set: everything except `GET /healthz` needs
  `Authorization: Bearer <key>` or `X-API-Key: <key>`.
- Not set: anyone who can reach the port can call it. Requests that carry a
  browser `Origin` are still refused (`403 origin_not_allowed`), so an open web
  page cannot drive a server on your machine.
- The key opens every harness of the server. Keep it in your backend.

## Routes

Under `/v1/harnesses/{slug}`:

| Route | Methods | Purpose |
|---|---|---|
| `/runs` | `POST` | one task, one answer |
| `/runs/{run_id}` | `GET` | status or full result |
| `/runs/{run_id}/messages`, `/stop`, `/model` | `POST` | steer, stop, or switch the model of a running run |
| `/messages` | `POST` | post a message in a new session |
| `/messages/{message_id}` | `GET` | status or result of a message |
| `/sessions` | `POST`, `GET` | create; list (`?external_id=`, `?limit=`, `?after=`) |
| `/sessions/{id}` | `GET`, `DELETE` | read; erase |
| `/sessions/{id}/messages` | `POST`, `GET` | post the next turn; read the history |
| `/files`, `/files/{id}` | `POST`, `GET`, `DELETE` | documents a run can read |
| `/data`, `/data/{collection}` | `GET`, `PUT`, `DELETE` | records a run can query |
| `/data/{collection}/records` | `GET` | read records: `limit`, `after`, `search` |
| `/data/{collection}/upsert` | `POST` | add or replace records by key |
| `/outcomes` | `POST` | what really happened, with the correction |
| `/traces/{run_id}` | `GET` | the run's journal, byte for byte |
| `/openapi.json` | `GET` | the typed contract |

Plus `GET /v1/harnesses` (what is served, with version and autopilot state) and
`GET /healthz`. A server with several harnesses also has
[one address for all of them](#the-project-address): `/v1/messages`,
`/v1/requests`, and `/v1/files` and `/v1/data` for what every harness may read.

Request bodies are JSON objects. An unknown field is an error, not ignored.

## Runs

```bash
curl -X POST localhost:8080/v1/harnesses/invoices/runs \
  -H 'Authorization: Bearer k' -H 'Content-Type: application/json' \
  -d '{"input": {"text": "INV #402 from Acme, EUR 980,00"}}'
```

| Field | Meaning |
|---|---|
| `input` | any JSON value; a string is passed as it is, anything else as sorted JSON |
| `messages` | a whole conversation your side keeps, instead of `input` |
| `file_ids` | uploaded files to mount, or [files of your bucket](#files-that-stay-in-your-bucket) |
| `attachments` | `[{name, content_base64}]`, for this run only |
| `expect` | `result` (default) or `any`; see [Results and replies](#results-and-replies) |
| `mode`, `callback_url` | see [Modes](#modes-sync-stream-async) |

The answer:

- `status: "success"` means the validators accepted the output. **Branch on
  `status` (or `ok`), not on the HTTP code**: a run that failed its checks still
  answers `200`.
- `parsed_output` is the output as JSON when the harness declares an
  `output_schema` validator and the run succeeded, else `null`.
- `run_id` is what [outcomes](#outcomes-and-corrections) and
  [traces](#routes) take. `cost_usd`, `usage`, `turns`, `duration_ms` and
  `version_hash` say what it took and which version answered.

### Typed input

Give the harness an `input_schema` and wrong input is refused with `422
invalid_input` before any model call:

```bash
hiveloom set input_schema ./schemas/input.json -d ./hiveloom/harnesses/invoices --json
```

`hiveloom run` checks it too (exit `3`). In a session it applies to a message's
`input`; a message with only `content` is [read into the fields](#words-become-fields).
Evolution can never change it: it is the contract your callers rely on.

## Sessions and messages

A session is a conversation the server keeps, so the caller posts only the new
message.

```bash
curl -X POST …/sessions -d '{"external_id": "ticket_8841", "metadata": {"tenant": "org_42"}}'
curl -X POST …/sessions/ses_…/messages -d '{"content": "Split line 2 into a credit note."}'
```

- A message carries `content`, `input` (structured data for the turn), or both,
  plus `file_ids` and `expect`.
- `reply` is `{role, content, parsed_output, artifacts}` on success and `null`
  otherwise, so an unverified answer is never mistaken for a reply. The rejected
  text stays readable in `output`.
- Turns of one session run one at a time, in order. Files a turn writes are there
  for the next one (100 MB per session); other sessions never see them.
- `GET …/messages` lists the conversation, `limit` (1–200, default 50) and
  `after` page through it.

### Words become fields

A harness with an `input_schema` also takes a message in plain words, so a chat box
needs no form and no format:

```json
{"content": "What do we still owe Acme for May?"}
→ {"status": "success", "kind": "result", "input": {"supplier": "Acme", "month": "2026-05"}, …}
```

One short model call reads the fields from the message and the conversation before
it, and code checks them against the schema. From there it is the same run as with
typed input: same tools, same validators.

| The message | What happens |
|---|---|
| gives every required field | the run starts; `input` in the answer shows the fields |
| leaves a required field out | the run ends with one question. `missing` names the fields. Post the answer in the same session |
| is a question about the job | answered in plain words, never with a result |
| is the fields as JSON, or the schema has a single text field | no extra model call |

- A field the message does not give is never guessed.
- With `expect: any` the question is a `reply`. With `expect: result` the status is
  `verify_failed` and `reason` holds the question.
- Send `input` when your code already has the fields: it costs one call less.
- It works for an `input_schema` of `type: object` with named `properties`. For any
  other, a message is passed on as it is.

### Results and replies

A harness with an `output_schema` can still be asked anything about its job.
`expect` says what the caller accepts, and `kind` says what came back:

| `expect` | The harness may answer with | Default for |
|---|---|---|
| `any` | a checked result, or plain words | `/messages`, `/sessions/{id}/messages`, the project address |
| `result` | a checked result only | `/runs`, `hiveloom run`, evals, `evolve` |

| `kind` | Meaning |
|---|---|
| `result` | went through every validator; `parsed_output` holds the data |
| `reply` | plain words. **No validator judged them**; `parsed_output` is `null` |
| `null` | the run did not succeed |

- Code that needs the data sends `"expect": "result"`: it gets a checked record or
  `verify_failed`, never prose.
- An answer that starts as a JSON object or array is always checked as a result.
  Once a result was refused in a run, only a result can end it: words are no way
  around a check.
- Guardrails, budgets, tools and redaction apply to both kinds.
- Replies, and runs that ended by asking for a missing field, are left out of success
  rates, worked examples and autopilot's cases, because nothing measured them.
  `hiveloom stats` counts them apart. An
  [outcome](#outcomes-and-corrections) with a `corrected_output` still makes a case.
- A harness without an `output_schema` always answers with `kind: "result"`, after
  the validators it has.

### While a session is busy

| `on_busy` | A message that arrives during a turn |
|---|---|
| `queue` (default) | runs as the next turn |
| `steer` | joins the running turn at its next model call: `202`, `status: "steered"`. If the turn ends first, it gets its own turn |
| `reject` | `409 session_busy`, and is not stored |

### Erasing a session

`DELETE …/sessions/{id}` removes the conversation and its workspace, the
journals and stored results of its runs, their rows in the Hive, and the cases
harvested from them. It answers `200` when done, or `202` when a turn was
running: that turn is stopped and the rest is erased when it ends. Uploaded
files belong to the harness, not the session: delete them separately, or give
them a `ttl_seconds`. A conversation that moved to another harness through the
[project address](#the-project-address) is a second session: erase both.

## The project address

On a server with several harnesses, `POST /v1/messages` takes a request for
whichever harness it belongs to:

```bash
curl -X POST localhost:8080/v1/messages -H 'Authorization: Bearer k' \
  -d '{"content": "What do we still owe Acme this month?"}'
```

| Route | Methods | Purpose |
|---|---|---|
| `/v1/messages` | `POST` | ask the project |
| `/v1/requests` | `GET` | what it was asked, newest first (`?status=`, `?limit=`, `?after=`) |
| `/v1/requests/{request_id}` | `GET`, `DELETE` | read, or poll an `async` request; forget |
| `/v1/files…`, `/v1/data…` | as for one harness | [files](#files) and [records](#data-collections) for every harness of the project |

The body takes `content`, `input`, `file_ids`, `session_id`, `expect` (default `any`),
`mode`, `external_id` and `metadata`. `file_ids` are files sent to `/v1/files`, and stay
with the task when it moves on. `callback_url` needs a harness's own address.

### How a harness is picked

- One short model call picks from the harnesses' `description`, and sees the names of
  the files that came along. Write what the harness does there, not what it is called.
- Code decides alone when it can: a `session_id` stays with its harness, an `input`
  goes only where the `input_schema` accepts it, and a project of one has no choice.
- The harness can give the task back with the `hand_back` tool, as `not_mine` or
  `too_big`, and may name a better one. The next harness then gets the original
  request, with the conversation so far when there is one.
- Each harness is asked once, three at most. Harnesses never call each other: the
  steps are code, so there is no loop.
- An answer that failed its checks is returned as it is, not tried elsewhere.

### What the project is for

`description` in `project.yaml` says it in a sentence or two:

```yaml
project: back-office
description: Handles the invoices and orders of a paper wholesaler.
```

| No harness does the request, and it is | `status` | Kept |
|---|---|---|
| something the project is for | `unrouted` | yes, with its text: a harness to build |
| something else | `out_of_scope` | without its text, for 24 hours |

Both answer `200` with `ok: false`, `reply: null` and a `reason` you can show. Without a
`description`, every such request is `unrouted`.

### What comes back

The message answer, plus:

| Field | Meaning |
|---|---|
| `request_id` | the request; `run_id` is the run that answered |
| `harness` | who answered; use its address for `/outcomes` and `/traces` |
| `route` | every harness that had it: `harness`, `run_id`, `status`, `cost_usd`, and `reason` and `note` when it gave it back |
| `cost_usd` | everything spent, choosing included |

- A follow-up with the same `session_id` goes to the same harness. When that
  harness gives it back, the answer carries a new `session_id`: use that one next.
- A stream has a `routed` event each time a harness gets the request.
- `500 router_unavailable`: the model that picks could not be reached.

### Requests nobody took

When no harness fits, the answer is `200` with `ok: false`, `status: "unrouted"`,
`reply: null` and a `reason` that says what the project does.

`GET /v1/requests?status=unrouted` lists them with their text as `content`, after
the redaction of every harness, and the names of their files: the list of what to
build next. The newest 500 stay until you delete them. Other requests are kept for 24
hours, without their text. `hiveloom requests` prints the same list.

### Ask without a server

`hiveloom ask` is the project address as a command. It needs no server and no key, only
the credentials of the model provider:

```bash
hiveloom ask "What do we still owe Acme for May?" -d ./hiveloom --json
hiveloom ask "Read this one" --file ./may.csv -d ./hiveloom
hiveloom ask "And this" --file bucket://orders/2026/12/orders-1042.csv -d ./hiveloom
hiveloom ask "The one from Milan" --session ses_… -d ./hiveloom    # answer its question
hiveloom requests -d ./hiveloom --json                             # what nobody could do
```

| Exit | When |
|---|---|
| `0` | answered; `kind` is `result` or `reply` |
| `1` | not answered: a check failed, `unrouted` or `out_of_scope` |
| `2`, `3`, `4` | guardrail halt; wrong request; runtime error |

- It uses the same state folder as `hiveloom serve`, so a conversation can go on in
  either. While a server runs on the project, `ask` is refused; `requests` works.
- A copy of a file given with `--file` is kept for 24 hours; one of a bucket is not kept.
- On a folder with one harness, that harness answers.

## Modes: sync, stream, async

| `mode` | Answer |
|---|---|
| `sync` (default) | `200` with the result |
| `stream` | one event per line (NDJSON), or server-sent events with `Accept: text/event-stream` |
| `async` | `202` with `run_id` (and `message_id`), `status: "queued"`; poll, or pass a `callback_url` |

A stream starts with `run_accepted` or `message_accepted`, carries the run's
trace events, and ends with `run_result` or `message_completed`, which holds the
same fields as the sync answer. Closing the connection does not stop the run.

### Callbacks

With `callback_url`, the server posts the result when the run ends:

- `X-Hiveloom-Signature: sha256=<hex>` is the HMAC-SHA256 of the raw body with
  `HIVELOOM_WEBHOOK_SECRET` (default: the API key). Without either, the request
  is refused with `422 webhook_secret_missing`.
- Any `2xx` counts as delivered. Otherwise it is retried after 10 seconds, 1, 5
  and 30 minutes, and 2 hours, with the same body and the same
  `X-Hiveloom-Event-Id`. Deduplicate on that id.
- `callback` on `GET /messages/{id}` and `GET /runs/{id}` shows the delivery.

```python
expected = "sha256=" + hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
if not hmac.compare_digest(expected, headers["X-Hiveloom-Signature"]):
    raise PermissionError
```

## Files

`POST /files` takes `multipart/form-data` with one file part, or
`{name, content_base64, ttl_seconds}`; 50 MB at most. A run or session that
lists the `file_id` finds a read-only copy at `files/<name>`, and the task text
names it. Two different files with one name both appear, the second as
`files/<name>-<file_id>.<ext>`.

A file belongs to the harness it is sent to. One sent to `/v1/files` of a
[project](#the-project-address) belongs to the project: a request to the project
address takes it, and so does every harness's own `/runs`, `/messages` and `/sessions`.

### Files that stay in your bucket

A project can read files from an AWS S3 bucket instead of taking uploads. Connect a folder
in `project.yaml` under a name of your choice:

```yaml
buckets:
  orders:
    url: s3://acme-orders/incoming
    region: eu-central-1
```

Then name a file where a `file_id` goes, as `bucket://<name>/<path in the folder>`:

```bash
curl -X POST …/v1/messages -d '{"content": "Check this order list",
  "file_ids": ["bucket://orders/2026/12/orders-1042.csv"]}'
```

- The file is copied into the run's private folder just before the run, as
  `files/orders-1042.csv`, and deleted when the run ends. The server reads it with a
  signed request: no link to the file is made. The run gets no AWS identity and no
  network. In a session the file is read again for every message.
- What the agent reads of it goes to the model provider and into the journal, as with
  any file. The journal's `run_started` also has `file_sources`: the size, SHA-256,
  ETag and S3 version of the file this run had.
- Whoever may call the project may name any file of the connected folder. Connect the
  folder the work needs, not the whole bucket.
- 50 MB per file, 20 files per request. A message that names one waits for a busy
  session, also with `on_busy: "steer"`.
- A file that cannot be read fails the run before any model call: `404 file_not_found`
  (S3 answers the same for a missing file and a forbidden one, unless the role may list
  the bucket), `404 bucket_not_found`, `413 too_large` or `500 bucket_unavailable`.
- Runs with files, from a bucket or uploaded, are not collected as cases by autopilot.

### Access to the bucket without keys

`project.yaml` has no place for a key. `pip install 'hiveloom[s3]'`, and the server signs
in as the AWS identity the AWS SDK finds: the role of its machine or container, a workload
identity token (`AWS_ROLE_ARN` and `AWS_WEB_IDENTITY_TOKEN_FILE`), an `aws sso login`,
or keys in the environment. The role needs one permission:

```json
{"Effect": "Allow", "Action": "s3:GetObject",
 "Resource": "arn:aws:s3:::acme-orders/incoming/*"}
```

A bucket encrypted with a KMS key of your own also needs `kms:Decrypt` on that key.

`endpoint_url` is for a store that speaks S3 but is not AWS. An image built by
`hiveloom package --docker --serve` has what it needs.

`buckets` is for the machine that runs `hiveloom serve` or `hiveloom ask`. `cloud push`
does not send it: a linked server connects buckets its own way.

## Data collections

Load reference records once instead of putting them in every prompt:

```bash
curl -X PUT …/data/vendors -d '{"primary_key": "vendor_id",
  "records": [{"vendor_id": "V-100", "name": "Acme GmbH", "vat_rate": 0.19}]}'
```

Every run of the harness gets read-only `data/vendors.db` (SQLite, table
`records`, one typed column per field plus `_record` with the whole JSON) and
`data/vendors.jsonl`. A confined tool can query it with no network:

```python
db = sqlite3.connect("file:data/vendors.db?mode=ro", uri=True)
row = db.execute("SELECT name FROM records WHERE vendor_id = ?", (vendor_id,)).fetchone()
```

A collection sent to `/v1/data/{collection}` of a project is there in the runs of every
harness. A harness that has a collection of its own with the same name reads its own.

`PUT` replaces the collection. `POST …/upsert` replaces whole records by key; a
field the new record leaves out is gone. A refused write changes nothing. 50 MB
per request.

`GET …/records` reads them back in stored order, 50 at a time (`limit` up to
200). Pass `next` as `after` for the following page. `search=text` keeps the
records holding that text in any field, and `matching` counts them.

## Outcomes and corrections

Validators judge a run while it happens; your product finds out later what was
right. Send it:

```bash
curl -X POST …/outcomes -d '{"run_id": "run_…", "outcome": "failure",
  "detail": "the clerk changed the total",
  "corrected_output": {"total": 1250.5, "currency": "EUR"}}'
```

In an [autopilot](improving.md#autopilot) harness, `corrected_output` makes the run a
graded case: the next versions are measured on whether they produce those
values. Graded are the fields the contract already checks and the required
fields of the `output_schema`, when the value is a scalar of 120 characters at
most, up to 12 criteria. `harvest.expected_fields` in the answer lists them, and
`harvest.reason` says why nothing was kept. A later correction of the same run
replaces the values. From a shell: `hiveloom outcome <run_id> failure
--corrected-output '{…}'`.

A run that read uploaded files is recorded but not kept as a case, because a
later version could not replay it without the file.

## Retrying safely

Send an `Idempotency-Key` header (1–255 characters) with any `POST` on `/runs`,
`/messages`, `/sessions`, `/files` or `/outcomes`. For 24 hours, the same key
and body return the first answer with `Idempotent-Replayed: true` instead of
running again.

- Same key, different body: `422 idempotency_key_reused`.
- First request still running: `409 idempotency_in_progress`.
- A run that ended with `status: "error"` (the provider was down, say) is not
  remembered, so the retry runs it.

## Errors

`{"ok": false, "error": "<text>", "code": "<snake_case>"}`. Branch on `code`.

| HTTP | Meaning |
|---|---|
| `400` | malformed request, unknown field, bad id |
| `401`, `403` | missing or wrong key; browser origin not allowed |
| `404` | unknown harness, session, message, run, file, collection or bucket |
| `409` | session busy, run not finished, idempotent request in progress |
| `413` | body over 10 MB (50 MB for files and data) |
| `422` | understood, but the content is wrong: `invalid_input`, `invalid_record`, … |
| `429` | no capacity; wait `Retry-After` seconds |
| `500` | `harness_error` (the harness itself is broken), `run_failed`, `router_unavailable`, `bucket_unavailable`, `internal_error` |

## Capacity

By default four runs go at once. One-shot runs without files or data use the
harness folder as their working directory, so those go one at a time per
harness; give `--concurrency N` to lift that, or set `HIVELOOM_ISOLATE_RUNS=1`
to give every run its own copy. A `sync` or `stream` request that finds no room
gets `429 at_capacity`. `async` work and messages for a busy session wait, up to
1,000 per harness.

## State and restarts

Sessions, files and data live in `<harness>/.hiveloom/serve/`, journals in
`.hiveloom/traces/`, and what belongs to the project, with the requests to its
address, in `<project>/.hiveloom/serve/`. `--state-dir DIR` puts all of it under `DIR/<slug>/` and
`DIR/_project/`, for a mounted volume. One server at a time can use a state folder.

- Queued work continues after a restart. A run that was cut off is reported with
  `status: "error"`, `failure_kind: "interrupted"`, and never repeated on its
  own: it may already have spent money or called a tool.
- On `SIGTERM` the server stops accepting work and gives running work 8 seconds.
- An edited or evolved `harness.yaml` is picked up by the next run. Runs in
  flight finish on the version they started with.
- Results of one-shot runs are kept for 24 hours; after that `GET /runs/{id}`
  answers from the journal, which has `logging.redact` applied.

The API key gate is not a security perimeter: put TLS and your own gateway in
front when the port is reachable from another machine.
