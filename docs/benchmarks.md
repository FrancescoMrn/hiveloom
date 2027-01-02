# Benchmarks

Two reports: [current models](#current-models), measured on 23 December 2026,
and [earlier models](#earlier-models), kept as they were measured. Every number
comes from a suite in [`evals/`](../evals/README.md) that you can run yourself.

## Current models

Claude Haiku 5.5, Sonnet 5.6 and Opus 5.6 on two accounts-payable tasks.

**In short**

- **On long documents, a check makes a small model dependable.** Haiku 5.5 went
  from 83% to 98% right.
- **Rules moved into code make it cheaper and faster.** Haiku reached 100%, and
  every model cost half as much or less.
- **On short documents the gain is only cost and time.** Every setup was already
  right.
- **Both ideas work without hiveloom.** A loop written by hand, with the same
  check, scored and cost the same.

![Claude Haiku 5.5 on long statements. Rules in the prompt, no check: 83% right, $8.03 per 1,000, 37 seconds. Rules in the prompt, hiveloom check: 98%, $8.62, 39 seconds. Rules in code, hiveloom check: 100%, $3.39, 16 seconds.](assets/05-rules-in-code.png)

### What was tested

| Task | The model must | Test documents |
|---|---|---:|
| **Statements** | reconcile a supplier's statement of about 180 lines with the books, and list every difference | 30 |
| **Invoices** | turn one invoice into a record, and approve it or put it on hold | 60 |

Each task was built twice:

- **Rules in the prompt**: the model reads, looks up, compares, adds and decides.
- **Rules in code**: the model only reads. Code does the rest and ends the run.

The check refuses a record that breaks a rule, says why, and allows two more
tries. It never sees the right answer. "No check" is the first answer, taken as
it comes. Haiku ran every document three times. Sonnet and Opus ran 16
statements and 30 invoices once.

### Every run on the long statements

![A grid of 270 runs. Without a check, 75 of 90 were right, 7 were wrong and not flagged, 8 were cut off. With hiveloom's check, 88 of 90 were right, 8 of them after a retry. With rules in code and the check, all 90 were right, 6 of them after a retry.](assets/06-every-run.png)

- **Without a check**, 7 wrong records looked fine and 8 answers were cut off at
  the 16,000-token output limit.
- **With the check**, 88 of 90 were right. One wrong record still got through.
  One could not be fixed, and the run was marked as failed.
- **Rules in code still need the check.** Haiku miscopied document numbers in 6
  of 90 runs. The check caught all 6.
- **The check makes the answers repeat.** All three runs were right for 63% of
  statements without it, for 93% with it, and for 100% with rules in code too.

### Cost

![Cost per 1,000 documents, rules in the prompt against rules in code. Long statements: Haiku $8.62 to $3.39, Sonnet $73.08 to $35.63, Opus $144.01 to $71.14. Short invoices: Haiku $0.74 to $0.35, Sonnet $9.91 to $4.69, Opus $19.04 to $9.42.](assets/07-cost-by-model.png)

Haiku with its rules in code matched Sonnet and Opus on these statements, for 2%
to 5% of what they cost with the rules in the prompt.

![The cost of each of the 270 runs. The median is 0.77 cents without a check, 0.80 cents with hiveloom's check and 0.33 cents with the rules in code.](assets/08-cost-per-run.png)

Retries are the expensive runs, and there are few of them. The check added 7% to
the cost of the prompt version.

### hiveloom against a loop written by hand

![hiveloom's difference from a hand-written loop on Haiku 5.5. Cost: between minus 1% and plus 2%, no measurable difference. Time: plus 20% and plus 13% on invoices, plus 3% and plus 5% on statements.](assets/09-hiveloom-vs-loop.png)

- **Accuracy: the same.** The largest gap was 2 of 90 runs, which is not
  significant.
- **Time: about 0.3 seconds more per model call.** hiveloom asks the API to
  count the tokens before each call. On short tasks that shows.
- **What hiveloom adds** is not in this chart: you do not write or maintain the
  loop, and you get cost caps, a journal of every run, and tested changes.

### Limits

- The data is synthetic, and there are two tasks. No public benchmark was run.
- The statements were made long on purpose, after Haiku got every short practice
  case right.
- A higher output limit might have saved some of the 8 answers that were cut off.
- Sonnet and Opus ran fewer documents, once each, so their 100% says less.
- The check and the rules in code state the same rules. A rule we misunderstood
  is wrong in both.

Tables, intervals, low-effort runs and method:
[results](../evals/accounts-payable/RESULTS.md) ·
[how to run it](../evals/accounts-payable/README.md) ·
[one line per run](../evals/accounts-payable/runs.csv)

## Earlier models

Claude Haiku 4.5, Sonnet 5, Opus 5 and local models, measured with earlier
versions of hiveloom. These suites have not been repeated on newer models.

### Does a harness rescue a weak model?

[article-extractor](../evals/article-extractor/RESULTS.md) reads 32 live pages,
three times each (96 runs per row). Raw and harness versions use the same prompt
and fetch tool.

![Task success, raw and with hiveloom. Haiku 4.5: 3% to 65%. Qwen3 4B: 58% to 69%. Qwen3.6 35B: 75% to 84%. Gemma4 12B: 92% to 90%. Sonnet 5 raw: 100%.](assets/01-task-success.png)

| Model | Task success | Hallucination | Cost per success | Median time |
|---|---:|---:|---:|---:|
| Claude Haiku 4.5, raw | 3% | 96% | $0.2212 | 5.8s |
| Claude Haiku 4.5 + hiveloom | **65%** | **11%** | **$0.0186** | 10.3s |
| Claude Sonnet 5, raw | 100% | 0% | $0.0073 | 6.4s |
| Qwen 3 4B, raw / harness | 58% / **69%** | 19% / 16% | local | 3.9s / 6.3s |
| Qwen 3.6 35B, raw / harness | 75% / **84%** | 16% / **0%** | local | 13.5s / 16.4s |
| Gemma 4 12B, raw / harness | **92%** / 90% | 1% / **0%** | local | 26.2s / 9.3s |

- **Haiku 4.5 gained 61.5 points** and cost 12× less per right answer.
- **Only Haiku's gain is significant** (p < 0.0001). The local models moved by 10
  points or less, which is noise at this size.
- **Raw Sonnet 5 beat them all**, on success and on cost. A harness rescues a
  model that cannot hold the output contract. It does not improve one that can.

Every output was checked word for word against the live page:

![Hallucination rate, raw and with hiveloom. Haiku 4.5: 96% to 11%. Qwen3 4B: 19% to 16%. Qwen3.6 35B: 16% to 0%. Gemma4 12B: 1% to 0%.](assets/02-hallucination.png)

![Cost per successful extraction. Haiku 4.5 raw $0.2212, Haiku 4.5 with hiveloom $0.0186, Sonnet 5 raw $0.0073.](assets/03-cost-per-success.png)

### Does it still help frontier models?

Two small probes on Opus 5 and Sonnet 5. The version without a check has the same
prompt, tools and limits. Only the check and its retry are removed.

![Every run. Summary and quotes: 4 of 5 right without a check and 5 of 5 with hiveloom, for both models. Page audit: Opus 5 went from 1 to 5 of 6, Sonnet 5 from 3 to 5 of 6, and the remaining wrong answer was flagged.](assets/10-frontier-models.png)

**Summary and quotes** ([article-digest](../evals/article-digest/RESULTS.md)): a
summary, five exact quotes and an outline of a page.

| Version | Right | Invented quotes | Cost per success |
|---|---:|---:|---:|
| Opus 5 + hiveloom | 5 of 5 | 0 | $0.0383 |
| Opus 5, no check | 4 of 5 | 0 | $0.0320 |
| Sonnet 5 + hiveloom | 5 of 5 | 0 | $0.0142 |
| Sonnet 5, no check | 4 of 5 | 0 | $0.0141 |

Neither model invented anything. One answer was not valid JSON, and one quote was
too short. With one run of difference per model, this shows what can go wrong,
not how often.

**Page audit** ([page-audit](../evals/page-audit/RESULTS.md)): every heading of a
page and an exact day count, when the fetch tool shows only part of the page.

| Version | Wrong, not flagged | Wrong, and flagged |
|---|---:|---:|
| Opus 5 + hiveloom | **0 of 6** | 1 of 6 |
| Opus 5, no check | 5 of 6 | 0 of 6 |
| Sonnet 5 + hiveloom | **0 of 6** | 1 of 6 |
| Sonnet 5, no check | 3 of 6 | 0 of 6 |

Without the check, both models returned incomplete lists and day counts that were
one day off, with no sign of it. With it, a run was either right or marked as failed.

### Prompt caching

A harness sends the same prompt every time, so the provider can cache it. On a
7,000-token prompt with Haiku 4.5, a run cost $0.0100 the first time and $0.0019
after that. [How caching works in hiveloom](models.md#prompt-caching)

![Prompt caching on a 7,000-token prompt with Haiku 4.5. First run $0.0100, every later run $0.0019, 81% less.](assets/04-prompt-caching.png)

## Redraw the charts

```bash
uv run --with matplotlib python docs/assets/make_benchmark_plots.py   # 05 to 10
uv run --with matplotlib python docs/assets/make_plots.py             # 01 to 04
```
