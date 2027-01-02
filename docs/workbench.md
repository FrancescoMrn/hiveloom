# The workbench

A local web app to build, run, debug and improve harnesses without learning the
command line first.

```sh
uv add hiveloom          # the framework your harnesses run on
npx hiveloom-workbench   # the workbench, fetched when you need it
```

It opens on <http://127.0.0.1:8770>.

| Option | Does |
|---|---|
| `--port` | moves it |
| `--dir PATH` | adds one harness, for this session |
| `--scan-dir PATH` | adds every harness under a folder (`./harnesses` is found by itself) |
| `--host 0.0.0.0` | when the browser is on another machine |

![The workbench: the copilot conversation on the left, the selected harness's workspace on the right](assets/workbench-chat.png)

## Chat on the left, facts on the right

You talk to a copilot that can create, check, run, diagnose and measure your
harnesses. Pick a harness, and its workspace opens beside the chat with the exact
state, not the copilot's summary of it:

| Tab | Shows |
|---|---|
| **Use** | a form that runs the harness, and the commands that call it from a backend |
| **Overview** | contract, model, tools, guardrails and checks |
| **Runs** | every run, with outcome, cost and turns |
| **Trace** | the whole journal of one run |
| **Versions** | the version graph, and two versions side by side |
| **Spec** | the spec, editable |
| **Improve** | proposed changes as diffs, and autopilot |
| **Research** | programs that improve the harness unattended |
| **Settings** | this harness's run model and memory |

Conversations are kept in a local database, so a refresh or a restart picks up
where you were.

## Set up a model

In **Settings → Models**, add a provider and its key: Anthropic, OpenAI, Mistral,
OpenRouter, or any OpenAI-compatible endpoint. Keys go to `~/.hiveloom/.env`,
readable only by you, and are never sent back to the browser. A custom endpoint goes
to `~/.hiveloom/providers.yaml`, so `hiveloom run` on this machine can use it too.

A harness keeps the model its spec names. If that provider has no key here, the run
uses the workbench's default model for that run only, and says so.

## Read a run

The **Trace** tab shows the [journal](journal.md) in order, with filters, the
integrity result, and the exact request at any model call.

![The Trace tab: the ordered journal, integrity result, event payload, and the folded context at a chosen model call](assets/workbench-trace.png)

While a run is going you can stop it, send it a message (and edit the message until
it is read), change its model, or switch its playbook. Each takes effect at the
next turn.

## Fork and compare

In **Trace**, pick the model call where things went wrong, fork there, change one
thing, and choose **Resume from turn N**. **Versions** then puts the two side by
side.

![The Versions tab: two harness versions compared, with deltas and changed failure signatures](assets/workbench-versions.png)

## Improve

- **Proposals** show the lines they would add or remove. The copilot can draft one;
  only you apply it. Code and playbook prompts stay off unless you tick them.
- **Autopilot** has four settings: Off, Ask me first, Auto except code, and Auto.
  **Run now** starts a cycle in the background. See
  [Autopilot](improving.md#autopilot).
- **Research** starts a [research program](research.md) from a form: goal, eval,
  budget, and what each tool may do. It runs in the background, resumes after a
  restart, and asks you when it needs an approval or a label. Its result arrives in
  **Improve**.

## Use it from your backend

**Use** runs the harness by hand and shows the two commands an application needs:
`hiveloom serve <folder>` and a `curl` to the [HTTP API](http-api.md). Conversations
your backend holds through `serve` are listed there too, unless the server keeps
them elsewhere with `--state-dir`.

## Safety

- A harness from elsewhere must be trusted before its code runs.
- Uploads cannot reach `.hiveloom` or `.env`.
- Every edit goes through the same checks as the command line, and frozen fields
  stay frozen.
- Harnesses run on your machine with your keys. Export a provider's key where you
  start the workbench, or put it in the harness's `.env`.

State lives in `~/.hiveloom/workbench/`, and the list of harnesses it made in
`~/.hiveloom/registry.yaml`. `HIVELOOM_HOME` moves all of it, and `HIVELOOM_UI_DB`
only the database. To work on the workbench itself, see
[its README](../devtools/ui/README.md).
