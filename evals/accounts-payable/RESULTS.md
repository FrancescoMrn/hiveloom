# Results: accounts-payable

Run on 2026-12-23 with Claude Haiku 5.5, Sonnet 5.6 and Opus 5.6 at medium
effort. Costs are list prices on that day. The same results in charts:
[Benchmarks](../../docs/benchmarks.md#current-models). Every run, one per line:
[runs.csv](runs.csv).

## Summary

Haiku 5.5 on the long statements, 90 runs per row. Opus 5.6 is there to compare.

| | Right | Accepted but wrong | Cost per 1,000 | Median time |
|---|---:|---:|---:|---:|
| Rules in the prompt, no check | 83% | 17% | $8.03 | 37s |
| Rules in the prompt, hiveloom | 98% | 1% | $8.62 | 39s |
| **Rules in code, hiveloom** | **100%** | **0%** | **$3.39** | **16s** |
| *Opus 5.6, rules in the prompt, no check (16 runs)* | 100% | 0% | $144.01 | 24s |

1. **A check with a retry fixes what a small model gets wrong on long work.** In
   the same runs, the right answers went from 83% to 100% (p < 0.001) for 7%
   more cost. Without the check, 7 of 90 answers looked fine and were wrong, and
   8 more were cut off by the output limit.
2. **Moving rules into code cuts the cost by half or more**, on every model: 51%
   to 53% on invoices and 51% to 61% on long statements. Runs were also 33% to
   61% shorter. The score did not drop anywhere.
3. **Code still needs the check.** With the rules in code, 5 of 90 first answers
   were wrong: Haiku had put the abbreviation for "credit note" in front of the
   document number. The check caught all 5.
4. **The check makes the facts repeat; code makes the output repeat.** All three
   runs on a statement were right for 63% of statements with no check, 93% with
   hiveloom's check and 100% with the rules in code as well. The identical
   record came back for 0%, 0% and 87%. That last gap is mostly list order:
   once the lists are sorted, the checked prompt version repeats for 93%.
5. **On short documents there was no score to gain.** Every setup got every
   invoice right, so there the saving is only cost and time.
6. **The score does not come from hiveloom.** A plain loop with the same check
   and the same tools scored the same (the 2-point gap is not significant) and
   cost the same. What hiveloom saves is writing and maintaining that loop.
   It was also slower: 0.3 seconds per model call, because it asks the API to
   count the tokens before each one.

### At low effort

The plain loop on Haiku 5.5 at low effort, 90 long statements and 180 invoices
per version. The pattern is the same:

| | Statements: no check | Statements: checked | Invoices: checked |
|---|---:|---:|---:|
| Rules in the prompt | 83% | 100% | 99% |
| Rules in code | 91% | 100% | 100% |

The invoice error that passed the check was a due date one day off. The check
cannot know the right date; the code version calculates it.

### Limits

- The data is synthetic, and there are two tasks. The statements were made long
  on purpose, after Haiku 5.5 got every short practice case right.
- About half of the unchecked failures on statements hit the output limit of
  16,000 tokens. A higher limit might have saved some of them.
- The rules in the check and the rules in code say the same thing, in separate
  code. If a rule is misunderstood, both are wrong.
- A first round of 462 runs is not in the tables. Its loops shared a prompt
  cache, which made its costs wrong. Its scores agree with these: one wrong
  invoice, from the plain loop with the rules in the prompt.

## Invoices

60 test invoices. Haiku ran each one three times; Sonnet and Opus ran 30 of
them once.

<!-- invoices: score.py -->
| Model | Arm | Runs | Right (95% CI) | Accepted but wrong | Flagged | Needed a retry | Right every time | Same record every time | Cost spread | Cost per 1,000 runs | Median time |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Haiku 5.5 | rules in prompt, no check | 180 | 100% (100–100) | 0% | 0% | – | 100% | 100% | 9% | $0.74 | 5.0s |
| Haiku 5.5 | rules in prompt, own loop | 180 | 100% (100–100) | 0% | 0% | 0% | 100% | 100% | 9% | $0.74 | 5.0s |
| Haiku 5.5 | rules in prompt, hiveloom | 180 | 100% (100–100) | 0% | 0% | 0% | 100% | 100% | 10% | $0.74 | 6.0s |
| Haiku 5.5 | rules in code, no check | 180 | 100% (100–100) | 0% | 0% | – | 100% | 100% | 6% | $0.35 | 2.4s |
| Haiku 5.5 | rules in code, own loop | 180 | 100% (100–100) | 0% | 0% | 0% | 100% | 100% | 6% | $0.35 | 2.4s |
| Haiku 5.5 | rules in code, hiveloom | 180 | 100% (100–100) | 0% | 0% | 0% | 100% | 100% | 8% | $0.35 | 2.7s |
| Sonnet 5.6 | rules in prompt, no check | 30 | 100% (100–100) | 0% | 0% | – | – | – | – | $9.91 | 4.3s |
| Sonnet 5.6 | rules in prompt, own loop | 30 | 100% (100–100) | 0% | 0% | 0% | – | – | – | $9.91 | 4.3s |
| Sonnet 5.6 | rules in code, hiveloom | 30 | 100% (100–100) | 0% | 0% | 0% | – | – | – | $4.69 | 2.5s |
| Opus 5.6 | rules in prompt, no check | 30 | 100% (100–100) | 0% | 0% | – | – | – | – | $19.04 | 4.7s |
| Opus 5.6 | rules in prompt, own loop | 30 | 100% (100–100) | 0% | 0% | 0% | – | – | – | $19.04 | 4.7s |
| Opus 5.6 | rules in code, hiveloom | 30 | 100% (100–100) | 0% | 0% | 0% | – | – | – | $9.42 | 2.9s |

| Compared on the same inputs | Cost | Time | Difference in right | Better / worse / same | p |
|---|---|---|---|---|---|
| Haiku 5.5 rules in prompt, own loop vs Haiku 5.5 rules in prompt, no check | +0% (+0 to +0) | +0% (+0 to +0) | +0.0 points | 0 / 0 / 60 | 1.000 |
| Haiku 5.5 rules in code, own loop vs Haiku 5.5 rules in code, no check | +0% (+0 to +0) | +0% (+0 to +0) | +0.0 points | 0 / 0 / 60 | 1.000 |
| Haiku 5.5 rules in prompt, hiveloom vs Haiku 5.5 rules in prompt, own loop | +1% (-0 to +2) | +20% (+18 to +22) | +0.0 points | 0 / 0 / 60 | 1.000 |
| Haiku 5.5 rules in code, hiveloom vs Haiku 5.5 rules in code, own loop | -1% (-3 to +1) | +13% (+11 to +16) | +0.0 points | 0 / 0 / 60 | 1.000 |
| Haiku 5.5 rules in code, own loop vs Haiku 5.5 rules in prompt, own loop | -53% (-54 to -51) | -52% (-53 to -50) | +0.0 points | 0 / 0 / 60 | 1.000 |
| Haiku 5.5 rules in code, hiveloom vs Haiku 5.5 rules in prompt, hiveloom | -53% (-55 to -52) | -54% (-56 to -53) | +0.0 points | 0 / 0 / 60 | 1.000 |
| Sonnet 5.6 rules in prompt, own loop vs Sonnet 5.6 rules in prompt, no check | +0% (+0 to +0) | +0% (+0 to +0) | +0.0 points | 0 / 0 / 30 | 1.000 |
| Sonnet 5.6 rules in code, hiveloom vs Sonnet 5.6 rules in prompt, own loop | -53% (-54 to -51) | -42% (-44 to -40) | +0.0 points | 0 / 0 / 30 | 1.000 |
| Opus 5.6 rules in prompt, own loop vs Opus 5.6 rules in prompt, no check | +0% (+0 to +0) | +0% (+0 to +0) | +0.0 points | 0 / 0 / 30 | 1.000 |
| Opus 5.6 rules in code, hiveloom vs Opus 5.6 rules in prompt, own loop | -51% (-52 to -49) | -37% (-39 to -34) | +0.0 points | 0 / 0 / 30 | 1.000 |
| Haiku 5.5 rules in code, hiveloom vs Sonnet 5.6 rules in prompt, no check | -96% (-97 to -96) | -34% (-37 to -31) | +0.0 points | 0 / 0 / 30 | 1.000 |
| Haiku 5.5 rules in code, hiveloom vs Opus 5.6 rules in prompt, no check | -98% (-98 to -98) | -40% (-43 to -38) | +0.0 points | 0 / 0 / 30 | 1.000 |

| Model | Arm | What was wrong, in all answers |
|---|---|---|
| Haiku 5.5 | rules in prompt, no check | none |
| Haiku 5.5 | rules in prompt, own loop | none |
| Haiku 5.5 | rules in prompt, hiveloom | none |
| Haiku 5.5 | rules in code, no check | none |
| Haiku 5.5 | rules in code, own loop | none |
| Haiku 5.5 | rules in code, hiveloom | none |
| Sonnet 5.6 | rules in prompt, no check | none |
| Sonnet 5.6 | rules in prompt, own loop | none |
| Sonnet 5.6 | rules in code, hiveloom | none |
| Opus 5.6 | rules in prompt, no check | none |
| Opus 5.6 | rules in prompt, own loop | none |
| Opus 5.6 | rules in code, hiveloom | none |
<!-- /invoices -->

## Statements

30 test statements of about 180 lines. Haiku ran each one three times; Sonnet
and Opus ran 16 of them once.

<!-- statements: score.py -->
| Model | Arm | Runs | Right (95% CI) | Accepted but wrong | Flagged | Needed a retry | Right every time | Same record every time | Cost spread | Cost per 1,000 runs | Median time |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Haiku 5.5 | rules in prompt, no check | 90 | 83% (74–91) | 17% | 0% | – | 63% | 0% | 14% | $8.03 | 36.9s |
| Haiku 5.5 | rules in prompt, own loop | 90 | 100% (100–100) | 0% | 0% | 17% | 100% | 0% | 21% | $8.58 | 37.5s |
| Haiku 5.5 | rules in prompt, hiveloom | 90 | 98% (94–100) | 1% | 1% | 10% | 93% | 0% | 18% | $8.62 | 38.8s |
| Haiku 5.5 | rules in code, no check | 90 | 94% (87–100) | 6% | 0% | – | 90% | 87% | 6% | $3.15 | 14.7s |
| Haiku 5.5 | rules in code, own loop | 90 | 100% (100–100) | 0% | 0% | 6% | 100% | 90% | 6% | $3.32 | 14.8s |
| Haiku 5.5 | rules in code, hiveloom | 90 | 100% (100–100) | 0% | 0% | 7% | 100% | 87% | 7% | $3.39 | 15.6s |
| Sonnet 5.6 | rules in prompt, no check | 16 | 100% (100–100) | 0% | 0% | – | – | – | – | $73.08 | 17.4s |
| Sonnet 5.6 | rules in prompt, own loop | 16 | 100% (100–100) | 0% | 0% | 0% | – | – | – | $73.08 | 17.4s |
| Sonnet 5.6 | rules in code, hiveloom | 16 | 100% (100–100) | 0% | 0% | 0% | – | – | – | $35.63 | 11.4s |
| Opus 5.6 | rules in prompt, no check | 16 | 100% (100–100) | 0% | 0% | – | – | – | – | $144.01 | 24.0s |
| Opus 5.6 | rules in prompt, own loop | 16 | 100% (100–100) | 0% | 0% | 0% | – | – | – | $144.01 | 24.0s |
| Opus 5.6 | rules in code, hiveloom | 16 | 100% (100–100) | 0% | 0% | 0% | – | – | – | $71.14 | 14.7s |

| Compared on the same inputs | Cost | Time | Difference in right | Better / worse / same | p |
|---|---|---|---|---|---|
| Haiku 5.5 rules in prompt, own loop vs Haiku 5.5 rules in prompt, no check | +7% (+3 to +11) | +4% (+2 to +7) | +16.7 points | 11 / 0 / 19 | <0.001 |
| Haiku 5.5 rules in code, own loop vs Haiku 5.5 rules in code, no check | +5% (+0 to +12) | +5% (+0 to +10) | +5.6 points | 3 / 0 / 27 | 0.250 |
| Haiku 5.5 rules in prompt, hiveloom vs Haiku 5.5 rules in prompt, own loop | +1% (-8 to +10) | +3% (-5 to +13) | -2.2 points | 0 / 2 / 28 | 0.500 |
| Haiku 5.5 rules in code, hiveloom vs Haiku 5.5 rules in code, own loop | +2% (-1 to +6) | +5% (+2 to +9) | +0.0 points | 0 / 0 / 30 | 1.000 |
| Haiku 5.5 rules in code, own loop vs Haiku 5.5 rules in prompt, own loop | -61% (-64 to -58) | -62% (-65 to -58) | +0.0 points | 0 / 0 / 30 | 1.000 |
| Haiku 5.5 rules in code, hiveloom vs Haiku 5.5 rules in prompt, hiveloom | -61% (-65 to -56) | -61% (-65 to -57) | +2.2 points | 2 / 0 / 28 | 0.500 |
| Sonnet 5.6 rules in prompt, own loop vs Sonnet 5.6 rules in prompt, no check | +0% (+0 to +0) | +0% (+0 to +0) | +0.0 points | 0 / 0 / 16 | 1.000 |
| Sonnet 5.6 rules in code, hiveloom vs Sonnet 5.6 rules in prompt, own loop | -51% (-54 to -48) | -36% (-43 to -28) | +0.0 points | 0 / 0 / 16 | 1.000 |
| Opus 5.6 rules in prompt, own loop vs Opus 5.6 rules in prompt, no check | +0% (+0 to +0) | +0% (+0 to +0) | +0.0 points | 0 / 0 / 16 | 1.000 |
| Opus 5.6 rules in code, hiveloom vs Opus 5.6 rules in prompt, own loop | -51% (-54 to -47) | -33% (-41 to -23) | +0.0 points | 0 / 0 / 16 | 1.000 |
| Haiku 5.5 rules in code, hiveloom vs Sonnet 5.6 rules in prompt, no check | -95% (-96 to -95) | -8% (-20 to +6) | +0.0 points | 0 / 0 / 16 | 1.000 |
| Haiku 5.5 rules in code, hiveloom vs Opus 5.6 rules in prompt, no check | -98% (-98 to -97) | -25% (-37 to -12) | +0.0 points | 0 / 0 / 16 | 1.000 |

| Model | Arm | What was wrong, in all answers |
|---|---|---|
| Haiku 5.5 | rules in prompt, no check | unreadable 8, discrepancy invented 7, discrepancy missed 6 |
| Haiku 5.5 | rules in prompt, own loop | none |
| Haiku 5.5 | rules in prompt, hiveloom | discrepancy missed 2, discrepancy invented 2 |
| Haiku 5.5 | rules in code, no check | discrepancy missed 5, discrepancy invented 5 |
| Haiku 5.5 | rules in code, own loop | none |
| Haiku 5.5 | rules in code, hiveloom | none |
| Sonnet 5.6 | rules in prompt, no check | none |
| Sonnet 5.6 | rules in prompt, own loop | none |
| Sonnet 5.6 | rules in code, hiveloom | none |
| Opus 5.6 | rules in prompt, no check | none |
| Opus 5.6 | rules in prompt, own loop | none |
| Opus 5.6 | rules in code, hiveloom | none |
<!-- /statements -->

## How to read the tables

- **No check**: the first answer, before any check. Same runs as "own loop".
- **Accepted but wrong**: a wrong record that nothing flagged.
- **Right every time**, **Same record every time**, **Cost spread**: over the
  three repeats of one document. The spread is the gap between the cheapest and
  the dearest repeat, as a share of the mean; the table shows the median.
- **Intervals** are 95% bootstrap intervals over documents. **p** is a paired
  permutation test over documents.
