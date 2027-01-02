#!/usr/bin/env python3
"""Score results/ against the right answers. The same scorer for every arm.

    python score.py --task statements --split test
    python score.py --write      # both tasks, test split, into RESULTS.md and runs.csv
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import pathlib
import random
import re
import statistics
from collections import Counter, defaultdict

ROOT = pathlib.Path(__file__).resolve().parent
NAMES = {"claude-haiku-5-5": "Haiku 5.5", "claude-sonnet-5-6": "Sonnet 5.6",
         "claude-opus-5-6": "Opus 5.6"}
ARMS = {"alone": "rules in prompt, no check", "own": "rules in prompt, own loop",
        "base": "rules in prompt, hiveloom",
        "alone-code": "rules in code, no check", "own-code": "rules in code, own loop",
        "code": "rules in code, hiveloom"}


def read(path: pathlib.Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def squash(text: object) -> str:
    return re.sub(r"[\W_]", "", str(text)).lower()


def wrong_parts(output: str, gold: dict) -> list[str]:
    """What differs from the right answer; ["unreadable"] if there is no record."""
    try:
        record = json.loads(output)
        assert isinstance(record, dict)
    except (json.JSONDecodeError, TypeError, AssertionError):
        return ["unreadable"]
    wrong = []
    for field, right in gold.items():
        got = record.get(field)
        if field == "discrepancies":
            want = {(squash(d["document"]), d["code"], round(d["amount"] * 100)) for d in right}
            have = {(squash(d["document"]), d["code"], round(d["amount"] * 100)) for d in got}
            wrong += ["discrepancy missed"] * bool(want - have)
            wrong += ["discrepancy invented"] * bool(have - want)
            continue
        if isinstance(right, float):
            same = isinstance(got, int | float) and abs(got - right) < 0.005
        elif field == "hold_reasons":
            same = isinstance(got, list) and sorted(set(got)) == right
        elif field == "invoice_number":
            same = squash(got) == squash(right)
        else:
            same = got == right
        if not same:
            wrong.append(field)
    return wrong


def load(task: str, split: str, effort: str = "") -> list[dict]:
    gold = {c["id"]: c["expected"] for c in read(ROOT / "data" / task / f"cases-{split}.jsonl")}
    rows = []
    for r in read(ROOT / "results" / "runs" / f"{task}-{split}{effort and f'-{effort}'}.jsonl"):
        views = [(r["arm"], r, r["status"] == "success")]
        if r.get("first"):  # nothing checks the first answer, so it is accepted
            unchecked = {"own": "alone", "own-code": "alone-code"}[r["arm"]]
            views.append((unchecked, {**r, **r["first"]}, True))
        for arm, view, accepted in views:
            wrong = wrong_parts(view["output"], gold[r["case"]])
            rows.append({
                "arm": arm, "model": r["model"], "case": r["case"], "rep": r["rep"],
                "wrong": wrong, "right": accepted and not wrong, "accepted": accepted,
                "accepted_wrong": accepted and bool(wrong),
                "output": view["output"], "cost": view["cost_usd"],
                "seconds": view["seconds"], "retries": r["retries"],
            })
    return rows


def by_case(rows: list[dict], key: str) -> dict[str, float]:
    groups = defaultdict(list)
    for r in rows:
        groups[r["case"]].append(float(r[key]))
    return {case: statistics.mean(v) for case, v in groups.items()}


def canonical(output: str) -> str:
    try:  # 1250 and 1250.00 are the same amount
        return json.dumps(json.loads(output, parse_int=float), sort_keys=True)
    except json.JSONDecodeError:
        return output


def repeats(rows: list[dict]) -> tuple[float, float, float] | None:
    """For inputs that ran more than once: (share right every time, share with the
    identical record every time, median spread of cost between the repeats)."""
    groups = defaultdict(list)
    for r in rows:
        groups[r["case"]].append(r)
    groups = {case: g for case, g in groups.items() if len(g) > 1}
    if not groups:
        return None
    spread = [(max(c) - min(c)) / statistics.fmean(c)
              for c in ([r["cost"] for r in g] for g in groups.values())]
    return (statistics.fmean(all(r["right"] for r in g) for g in groups.values()),
            statistics.fmean(len({canonical(r["output"]) for r in g}) == 1
                             for g in groups.values()),
            statistics.median(spread))


def interval(values: list[float], draws: int = 4000) -> tuple[float, float]:
    """95% bootstrap interval of a mean over inputs, the unit that was sampled."""
    rng = random.Random(0)
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(draws))
    return means[int(draws * 0.025)], means[int(draws * 0.975)]


def ratio(a: list[dict], b: list[dict], key: str) -> tuple[float, float, float]:
    """What b uses as a share of a, on the same inputs, with a 95% interval."""
    left, right = by_case(a, key), by_case(b, key)
    both = sorted(left.keys() & right.keys())
    rng, ratios = random.Random(0), []
    for _ in range(2000):
        some = rng.choices(both, k=len(both))
        ratios.append(sum(right[c] for c in some) / sum(left[c] for c in some))
    ratios.sort()
    mid = sum(right[c] for c in both) / sum(left[c] for c in both)
    return mid, ratios[50], ratios[1949]


def change(a: list[dict], b: list[dict], key: str) -> str:
    mid, low, high = ratio(a, b, key)
    return f"{100 * (mid - 1):+.0f}% ({100 * (low - 1):+.0f} to {100 * (high - 1):+.0f})"


def sign_flip_p(diffs: list[float], draws: int = 20000) -> float:
    """Two-sided paired permutation test over inputs."""
    diffs = [d for d in diffs if d]
    if not diffs:
        return 1.0
    observed, rng = abs(sum(diffs)), random.Random(0)
    if len(diffs) <= 14:
        sums = [abs(sum(d if bits >> i & 1 else -d for i, d in enumerate(diffs)))
                for bits in range(2 ** len(diffs))]
        return sum(s >= observed - 1e-9 for s in sums) / len(sums)
    hits = sum(abs(sum(d if rng.random() < .5 else -d for d in diffs)) >= observed - 1e-9
               for _ in range(draws))
    return (hits + 1) / (draws + 1)


def pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def report(rows: list[dict]) -> list[str]:
    groups = defaultdict(list)
    for r in rows:
        groups[r["model"], r["arm"]].append(r)
    order = sorted(groups, key=lambda k: (list(NAMES).index(k[0]), list(ARMS).index(k[1])))
    out = ["| Model | Arm | Runs | Right (95% CI) | Accepted but wrong | Flagged "
           "| Needed a retry | "
           "Right every time | Same record every time | Cost spread | "
           "Cost per 1,000 runs | Median time |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for key in order:
        g = groups[key]
        n, right, cost = len(g), sum(r["right"] for r in g), sum(r["cost"] for r in g)
        low, high = interval(list(by_case(g, "right").values()))
        retried = pct(sum(r["retries"] > 0 for r in g) / n) if "alone" not in key[1] else "–"
        again = " | ".join(map(pct, repeats(g) or ())) or "– | – | –"
        out.append(
            f"| {NAMES[key[0]]} | {ARMS[key[1]]} | {n} | {pct(right / n)} "
            f"({100 * low:.0f}–{100 * high:.0f}) "
            f"| {pct(sum(r['accepted_wrong'] for r in g) / n)} "
            f"| {pct(sum(not r['accepted'] for r in g) / n)} "
            f"| {retried} | {again} | ${1000 * cost / n:,.2f} "
            f"| {statistics.median(r['seconds'] for r in g):.1f}s |")

    pairs = [((m, a), (m, b)) for m in NAMES
             for a, b in (("alone", "own"), ("alone-code", "own-code"), ("own", "base"),
                          ("own-code", "code"), ("own", "own-code"),
                          ("base", "code"), ("own", "code"))
             if (a, b) != ("own", "code") or (m, "base") not in groups]
    pairs += [((m, "alone"), ("claude-haiku-5-5", "code")) for m in list(NAMES)[1:]]
    out += ["", "| Compared on the same inputs | Cost | Time | Difference in right "
            "| Better / worse / same | p |", "|---|---|---|---|---|---|"]
    for a, b in pairs:
        if a not in groups or b not in groups:
            continue
        left, right = by_case(groups[a], "right"), by_case(groups[b], "right")
        diffs = [right[c] - left[c] for c in left if c in right]
        up, down = sum(d > 0 for d in diffs), sum(d < 0 for d in diffs)
        p = sign_flip_p(diffs)
        out.append(
            f"| {NAMES[b[0]]} {ARMS[b[1]]} vs {NAMES[a[0]]} {ARMS[a[1]]} "
            f"| {change(groups[a], groups[b], 'cost')} | {change(groups[a], groups[b], 'seconds')} "
            f"| {100 * statistics.fmean(diffs):+.1f} points | {up} / {down} / "
            f"{len(diffs) - up - down} | {'<0.001' if p < .001 else f'{p:.3f}'} |")

    out += ["", "| Model | Arm | What was wrong, in all answers |", "|---|---|---|"]
    for key in order:
        fields = Counter(f for r in groups[key] for f in r["wrong"])
        text = ", ".join(f"{f} {c}" for f, c in fields.most_common()) or "none"
        out.append(f"| {NAMES[key[0]]} | {ARMS[key[1]]} | {text} |")
    return out


def result(run: dict) -> str:
    if not run["accepted"]:
        return "flagged"
    if run["wrong"]:
        return "cut off" if run["wrong"] == ["unreadable"] else "wrong"
    return "right after retry" if run["retries"] and "alone" not in run["arm"] else "right"


def write_csv() -> None:
    """One line per run, without the documents. plots.py draws from it. `record` is a
    hash of the answer: equal hashes are identical records."""
    with (ROOT / "runs.csv").open("w", encoding="utf-8", newline="") as file:
        out = csv.writer(file, lineterminator="\n")
        out.writerow(["task", "effort", "model", "arm", "case", "rep", "result", "retries",
                      "cost_usd", "seconds", "record"])
        for task, split in (("invoices", "test"), ("statements", "long-test")):
            for effort in ("", "low"):
                rows = load(task, split, effort)
                rows.sort(key=lambda r: (list(NAMES).index(r["model"]),
                                         list(ARMS).index(r["arm"]), r["case"], r["rep"]))
                for r in rows:
                    record = hashlib.sha256(canonical(r["output"]).encode()).hexdigest()[:8]
                    out.writerow([task, effort or "medium", r["model"], r["arm"], r["case"],
                                  r["rep"], result(r), r["retries"], f"{r['cost']:.6f}",
                                  f"{r['seconds']:.1f}", record])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--task", choices=("invoices", "statements"))
    ap.add_argument("--split", default="test", help="long-test for the long statements")
    ap.add_argument("--effort", default="", help="low: the runs made with --effort low")
    ap.add_argument("--write", action="store_true", help="update RESULTS.md and runs.csv")
    args = ap.parse_args()
    if not args.write:
        print("\n".join(report(load(args.task, args.split, args.effort))))
        return
    path = ROOT / "RESULTS.md"
    text = path.read_text("utf-8")
    for task in ("invoices", "statements"):
        start, end = f"<!-- {task}: score.py -->\n", f"<!-- /{task} -->"
        head, rest = text.split(start)
        rows = load(task, "long-test" if task == "statements" else "test")
        text = "\n".join([head + start.rstrip(), *report(rows), end])
        text += rest.split(end)[1]
    path.write_text(text, encoding="utf-8")
    write_csv()


if __name__ == "__main__":
    main()
