# Use cases

Three ways teams put hiveloom to work. Each one has the same shape:

- **One job** with a declared boundary: which tools, how many turns, how much money.
- **A check written in code** that decides whether an answer counts.
- **Evidence from every run** that the next improvement is measured against.

| Your situation | Start with |
|---|---|
| Inputs arrive in many formats and must come out as clean records | [1. Messy documents into clean records](#1-messy-documents-into-clean-records) |
| The answer must agree with a system you already trust | [2. A queue checked against the system of record](#2-a-queue-checked-against-the-system-of-record) |
| Your product needs one narrow AI step it can rely on | [3. A backend that calls the harness](#3-a-backend-that-calls-the-harness) |

Every command accepts `--json`. Commands that call a model need credentials
for the configured provider (`ANTHROPIC_API_KEY` for the default).

## 1. Messy documents into clean records

**The situation**

- Invoices, claims, or notices arrive in every format a vendor can invent.
- A rigid template breaks on the next new format. A frontier model on every
  document is too slow and too expensive at volume.

**Set it up**

```bash
export ANTHROPIC_API_KEY=sk-...

hiveloom bootstrap "Normalize messy invoice notices into canonical JSON" \
  -o ./invoice-normalizer \
  --example "INV #401 total EUR 1.250,50 due 15/01/2027" \
  --example "Rechnung 77/B, Summe 980,00 EUR, zahlbar bis 01.02.2027" \
  --mode auto_declarative \
  --budget 10 --cycle-budget 1 --json
```

- `--example` (repeatable) or `--seeds <file-or-folder>` gives it real inputs to
  learn the shape from.
- `--mode` decides how much it may change without you:
  - `manual`: every improvement waits in the review queue.
  - `auto_declarative`: instructions, steps, and skills are applied when
    confirmed; helper-code changes wait for review.
  - `auto_confirmed` (the default): confirmed helper-code changes are applied
    too.
- `--budget` and `--cycle-budget` cap what self-improvement may spend, in USD.

**Use it**

```bash
hiveloom run ./invoice-normalizer \
  --input-text "INV #402 from Acme, total EUR 980,00" --json
```

- Exit code `0`: the validators accepted the answer. `1`: they rejected it.
  `2`: a guardrail (cost, turns, time) stopped the run.
- When you learn later that an accepted answer was wrong, say so. That label
  becomes a test case:

```bash
hiveloom outcome <run_id> failure --detail "VAT total is wrong" --json
```

**Watch it improve**

```bash
hiveloom autopilot status ./invoice-normalizer --json   # dataset, spend, promotions
hiveloom proposals list ./invoice-normalizer --json     # changes waiting for review
hiveloom autopilot rollback ./invoice-normalizer --json # undo the last promotion
```

**What you get**

- A folder you own: `harness.yaml`, helper code under `tools/confined/`, skills.
- A living test set built from your own traffic. With the defaults, an
  improvement cycle starts after 2 failed runs, after 4 friction events (signs
  that a run struggled), or after 8 runs if any of them failed or struggled.
  Cycles are at least 15 minutes apart.
- Changes that were measured before they were kept, and an automatic rollback
  if live results get worse afterwards.

**To put it behind an API:** `hiveloom serve ./invoice-normalizer --port 8080`,
then `POST /v1/runs` with `{"input": "..."}`. See [use case 3](#3-a-backend-that-calls-the-harness).

Go deeper: [autopilot](improving.md#autopilot).

## 2. A queue checked against the system of record

**The situation**

- A support queue has to be triaged every morning.
- The report must cover every open ticket exactly once and never mention a
  ticket that does not exist. "Looks plausible" is not acceptable.

**Set it up**

The [`ticket-triage`](../harnesses/ticket-triage) demo is this use case, ready
to run from a clone of the repository:

```bash
cd harnesses/ticket-triage
hiveloom mcp list-tools --dir . --json        # what the harness can reach; no model call
hiveloom run . --input-text "Triage all currently open tickets." --dry-run --json
cp .env.example .env                          # add ANTHROPIC_API_KEY
hiveloom trust .                              # approve the folder's code once
hiveloom run . --input-text "Triage all currently open tickets." --json
hiveloom trace <run_id> --verify --json       # the journal, with its integrity check
```

**How it works**

- The ticket system is an MCP server, and it is the harness's only source of
  data: no other tool is declared.
- A validator written in code (`validators/check_triage.py`) compares the
  report with the ticket system.
- A report that skips or invents a ticket ends the run as `verify_failed`
  (exit code `1`). It is never returned as a success.

**What you get**

- A result a downstream automation can build on: either checked, or labelled
  as failed.
- A journal that shows which tickets were read, in what order, at what cost.

Go deeper: the [demo's README](../harnesses/ticket-triage/README.md) and
[task confinement](task-confinement.md).

## 3. A backend that calls the harness

**The situation**

- Your application has a step that needs a model: normalize an invoice, sort a
  request, draft an answer from your own documents.
- The step runs thousands of times a week, and the code after it needs to know
  whether the answer can be trusted.

**Set it up**

Keep the harness in your application's repository, in a `hiveloom/` folder, and
serve it next to your backend:

```bash
hiveloom bootstrap "Turn supplier invoices into clean JSON" \
  -o hiveloom/harnesses/invoices               # also creates hiveloom/project.yaml
hiveloom trust hiveloom/harnesses/invoices     # approve the folder's code once
export HIVELOOM_API_KEY=choose-a-long-random-key
hiveloom serve ./hiveloom --port 8080
```

**Use it**

```bash
curl -X POST http://localhost:8080/v1/harnesses/invoices/runs \
  -H "Authorization: Bearer $HIVELOOM_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"input": "INV #402 from Acme, total EUR 980,00"}'
```

The answer is JSON. Three fields matter most:

- `status`: `success` means the validators accepted the output. Anything else
  means your code should not use it.
- `output`: what the harness produced.
- `run_id`: keep it. It finds the journal of this run, and it is how you report
  later that an accepted answer was wrong.

When a person fixes the answer in your product, send the fixed version back:

```bash
curl -X POST http://localhost:8080/v1/harnesses/invoices/outcomes \
  -H "Authorization: Bearer $HIVELOOM_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"run_id": "run_…", "outcome": "failure", "corrected_output": {"total": 980.0}}'
```

The correction becomes a test case, and later versions are measured on it.

**You do not have to pick the harness, or the format**

With several harnesses in the project, write what you need to the project itself:

```bash
curl -X POST http://localhost:8080/v1/messages \
  -H "Authorization: Bearer $HIVELOOM_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"content": "Why is invoice 402 higher than last month?"}'
```

- The project picks the harness whose job it is. One that cannot do it passes it on.
- Your words become the fields the harness needs. If one is missing, the answer is a
  question, not a guess.
- The answer is a checked result or a reply in plain words, and `kind` says which.
- What no harness can do yet is kept in a list. It shows you which harness to build next.
- What the project is not for gets a short no. Say what it is for in `project.yaml`:
  `description: Handles the invoices of a paper wholesaler.`

So a chat box in your product can send what people type, and your code still gets
checked data.

Try the same thing on your laptop, without a server:

```bash
hiveloom ask "Why is invoice 402 higher than last month?" -d ./hiveloom
hiveloom ask "Read this one" --file ./may.pdf -d ./hiveloom
hiveloom requests -d ./hiveloom      # what nobody could do
```

The same server also keeps conversations, takes files, and holds reference
data such as a vendor list, for one harness or for all of them. See the
[HTTP API](http-api.md).

**What you get**

- Your users talk to your product. Only your backend talks to hiveloom, with a
  key the browser never sees.
- Each call costs what the small executor model costs, inside the harness's own
  budget.
- A harness built with `bootstrap` keeps learning from those calls in the
  background.

Go deeper: the [HTTP API](http-api.md) and
[deploying a harness](deploying.md).

## When hiveloom is the wrong tool

- **One-off, open-ended exploration.** Use a general agent.
- **Success cannot be checked by code at all.** Without an acceptance check
  there is nothing to measure an improvement against.
- **A frontier model already meets the contract every time and cost is no
  concern.** The harness then buys a compliance floor, not accuracy. See the
  [measured results](../evals/README.md).
