"""Draw charts 05 to 10 for docs/benchmarks.md.

    uv run --with matplotlib python docs/assets/make_benchmark_plots.py

05 to 09 are computed from evals/accounts-payable/runs.csv, one line per run; no
number is typed in. 10 is transcribed from the RESULTS.md of article-digest and
page-audit. Charts 01 to 04 come from make_plots.py.
"""
# ruff: noqa: E402 - matplotlib.use() must run before pyplot is imported.
import csv
import statistics
import sys
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

OUT = Path(__file__).resolve().parent
SUITE = OUT.parents[1] / "evals" / "accounts-payable"
sys.path.insert(0, str(SUITE))
from score import ratio

W = 8.6  # inches, every chart
INK, INK2, MUTED, AXIS = "#191919", "#666666", "#8a8a8a", "#c2c2c2"
ORANGE, LIGHT, BLUE = "#eb6834", "#84b9f3", "#2a78d6"  # no check, check, check + code
# What happened to a run: fill, sign, sign colour. The sign repeats what the colour says.
RESULTS = {
    "right": ("#d6e8fc", "", INK),
    "right after retry": (BLUE, "+", "white"),
    "flagged": ("#fbb315", "!", "#0b0b0b"),
    "wrong": ("#dc3c3d", "×", "white"),
    "cut off": ("#7d2a2b", "–", "white"),
}
SETUPS = [("alone", "Rules in the prompt,\nno check", ORANGE),
          ("base", "Rules in the prompt,\nhiveloom check", LIGHT),
          ("code", "Rules in code,\nhiveloom check", BLUE)]
MODELS = [("claude-haiku-5-5", "Haiku 5.5"), ("claude-sonnet-5-6", "Sonnet 5.6"),
          ("claude-opus-5-6", "Opus 5.6")]
STATEMENTS = "30 supplier statements of about 180 lines × 3 runs · Claude Haiku 5.5"

plt.rcParams.update({
    "figure.facecolor": "white", "axes.facecolor": "white", "savefig.facecolor": "white",
    "font.family": "sans-serif",
    "font.sans-serif": ["Arial", "Liberation Sans", "DejaVu Sans"],
    "text.color": INK, "axes.edgecolor": AXIS, "xtick.color": INK2, "ytick.color": INK,
})


def runs() -> list[dict]:
    with (SUITE / "runs.csv").open(encoding="utf-8") as file:
        rows = [r for r in csv.DictReader(file) if r["effort"] == "medium"]
    for r in rows:
        r["cost"], r["seconds"] = float(r["cost_usd"]), float(r["seconds"])
        r["right"] = r["result"].startswith("right")
    return rows


ROWS = runs()


def pick(task: str, model: str, arm: str) -> list[dict]:
    return [r for r in ROWS if (r["task"], r["model"], r["arm"]) == (task, model, arm)]


HAIKU = {arm: pick("statements", "claude-haiku-5-5", arm) for arm, _, _ in SETUPS}


def per_1000(rows: list[dict]) -> float:
    return 1000 * statistics.fmean(r["cost"] for r in rows)


def share_right(rows: list[dict]) -> float:
    return 100 * statistics.fmean(r["right"] for r in rows)


def figure(height: float, title: str, subtitle: str):
    """A figure with its title, and one function that adds axes placed in inches."""
    fig = plt.figure(figsize=(W, height), dpi=200)
    fig.text(0.1 / W, 1 - 0.14 / height, title, fontsize=13, fontweight="bold", va="top")
    fig.text(0.1 / W, 1 - 0.42 / height, subtitle, fontsize=9, color=INK2, va="top")

    def place(left: float, bottom: float, width: float, tall: float):
        ax = fig.add_axes((left / W, bottom / height, width / W, tall / height))
        for side in ("top", "right", "bottom"):
            ax.spines[side].set_visible(False)
        ax.tick_params(length=0, labelsize=9)
        return ax

    return fig, place


def save(fig, name: str) -> None:
    fig.savefig(OUT / name)
    plt.close(fig)
    print("wrote", name)


def cell(ax, x: float, y: float, size: float, result: str) -> None:
    fill, sign, ink = RESULTS[result]
    ax.add_patch(FancyBboxPatch((x, y), size, size, linewidth=0, facecolor=fill,
                                boxstyle=f"round,pad=0,rounding_size={size * 0.16}"))
    if sign:
        ax.text(x + size / 2, y + size * 0.47, sign, ha="center", va="center", color=ink,
                fontsize=size * 45, fontweight="bold")


def canvas(place, height: float):
    """Axes over the whole figure, in inches, for things drawn by hand."""
    ax = place(0, 0, W, height)
    ax.set_xlim(0, W)
    ax.set_ylim(0, height)
    ax.axis("off")
    return ax


def legend(ax, y: float, names: list[tuple[str, str]], x: float = 0.1) -> None:
    for result, words in names:
        cell(ax, x, y, 0.16, result)
        text = ax.text(x + 0.23, y + 0.075, words, fontsize=8.5, color=INK2, va="center")
        box = text.get_window_extent(ax.figure.canvas.get_renderer())
        x += 0.23 + box.width / ax.figure.dpi + 0.24


def rules_in_code() -> None:
    first, last = HAIKU["alone"], HAIKU["code"]
    fig, place = figure(
        3.15, f"The same small model: from {share_right(first):.0f}% to {share_right(last):.0f}% "
        f"right, at {100 * per_1000(last) / per_1000(first):.0f}% of the cost", STATEMENTS)
    panels = [("Right answers", share_right, "{:.0f}%"),
              ("Cost per 1,000 statements", per_1000, "${:.2f}"),
              ("Median time", lambda g: statistics.median(r["seconds"] for r in g), "{:.0f} s")]
    for i, (name, measure, form) in enumerate(panels):
        ax = place(1.75 + i * 2.3, 0.2, 1.95, 1.95)
        values = [measure(HAIKU[arm]) for arm, _, _ in SETUPS]
        ax.barh([2, 1, 0], values, height=0.56, color=[c for _, _, c in SETUPS])
        for y, value in zip([2, 1, 0], values, strict=True):
            ax.text(value + max(values) * 0.03, y, form.format(value), va="center",
                    fontsize=11, fontweight="bold" if y == 0 else "normal")
        ax.set_xlim(0, max(values) * 1.32)
        ax.set_ylim(-0.45, 2.45)
        ax.set_xticks([])
        ax.set_yticks([2, 1, 0], [n for _, n, _ in SETUPS] if i == 0 else ["", "", ""])
        ax.set_title(name, fontsize=9.5, color=INK2, loc="left", pad=8)
    save(fig, "05-rules-in-code.png")


def every_run() -> None:
    height, size, step = 4.35, 0.185, 0.215
    bad = {arm: sum(not r["right"] for r in rows) for arm, rows in HAIKU.items()}
    fig, place = figure(height, f"Failed runs out of 90: {bad['alone']} without a check, "
                        f"{bad['base']} with one, {bad['code']} with the rules in code as well",
                        "Every run: a column is one statement, its three squares are "
                        "three runs. Claude Haiku 5.5, statements of about 180 lines.")
    ax = canvas(place, height)
    for block, (arm, name, _) in enumerate(SETUPS):
        y0 = height - 1.55 - block * 0.98
        rows = HAIKU[arm]
        ax.text(0.1, y0 + 0.53, name, fontsize=9.5, va="center", linespacing=1.3)
        ax.text(0.1, y0 + 0.09, f"{sum(r['right'] for r in rows)} of {len(rows)} right",
                fontsize=9.5, fontweight="bold", va="center")
        cases = sorted({r["case"] for r in rows})
        for r in rows:
            cell(ax, 1.95 + cases.index(r["case"]) * step, y0 + (3 - int(r["rep"])) * step, size,
                 r["result"])
    legend(ax, 0.17, [("right", "right"), ("right after retry", "right after a retry"),
                      ("flagged", "wrong, and flagged"), ("wrong", "wrong, not flagged"),
                      ("cut off", "cut off at the output limit")])
    save(fig, "06-every-run.png")


def cost_by_model() -> None:
    fig, place = figure(3.55, "Rules in code cut the cost by half or more, on every model",
                        "Cost per 1,000 documents, with the check on. Every setup below was "
                        "98% to 100% right.")
    ax0 = canvas(place, 3.55)
    for x, color, words in ((0.95, LIGHT, "Rules in the prompt"), (2.5, BLUE, "Rules in code")):
        ax0.add_patch(plt.Rectangle((x, 2.72), 0.13, 0.13, color=color, linewidth=0))
        ax0.text(x + 0.2, 2.78, words, fontsize=9, color=INK2, va="center")
    for i, (task, name) in enumerate((("statements", "Long statements"),
                                      ("invoices", "Short invoices"))):
        ax = place(0.95 + i * 4.0, 0.15, 3.45, 2.15)
        # Sonnet and Opus ran the prompt version in the hand-written loop only.
        pairs = [(per_1000(pick(task, m, "base") or pick(task, m, "own")),
                  per_1000(pick(task, m, "code"))) for m, _ in MODELS]
        top = max(a for a, _ in pairs)
        for y, (a, b) in zip([2, 1, 0], pairs, strict=True):
            ax.barh(y + 0.19, a, height=0.33, color=LIGHT)
            ax.barh(y - 0.19, b, height=0.33, color=BLUE)
            ax.text(a + top * 0.02, y + 0.19, f"${a:.2f}", va="center", fontsize=9.5)
            price = ax.text(b + top * 0.02, y - 0.19, f"${b:.2f}", va="center", fontsize=9.5,
                            fontweight="bold")
            ax.annotate(f"−{100 * (1 - b / a):.0f}%", (1, 0.5), xycoords=price, va="center",
                        xytext=(7, 0), textcoords="offset points", fontsize=9.5, color=INK2)
        ax.set_xlim(0, top * 1.22)
        ax.set_ylim(-0.5, 2.5)
        ax.set_xticks([])
        ax.set_yticks([2, 1, 0], [n for _, n in MODELS] if i == 0 else ["", "", ""])
        ax.set_title(name, fontsize=9.5, color=INK2, loc="left", pad=6)
    save(fig, "07-cost-by-model.png")


def cost_per_run() -> None:
    cheapest = min(r["cost"] for arm in ("alone", "base") for r in HAIKU[arm])
    under = sum(r["cost"] < cheapest for r in HAIKU["code"])
    fig, place = figure(3.3, f"{under} of 90 runs with rules in code cost less than the "
                        "cheapest with rules in the prompt",
                        "Cost of every run, in US cents. " + STATEMENTS)
    ax = place(1.75, 0.55, 6.6, 1.95)
    for y, (arm, _, color) in zip([2, 1, 0], SETUPS, strict=True):
        rows = sorted(HAIKU[arm], key=lambda r: r["cost"])
        for i, r in enumerate(rows):
            again = r["retries"] != "0" and arm != "alone"  # the first answer has no retry
            ax.scatter(100 * r["cost"], y + ((i * 7) % 11 - 5) * 0.05, s=22, zorder=3,
                       facecolor="white" if again else color, edgecolor=color,
                       linewidth=1.3 if again else 0, alpha=1 if again else 0.75)
        middle = 100 * statistics.median(r["cost"] for r in rows)
        ax.plot([middle, middle], [y - 0.36, y + 0.36], color=INK, linewidth=1.6, zorder=4)
        ax.text(middle, y + 0.4, f"{middle:.2f}¢", ha="center", va="bottom", fontsize=9,
                fontweight="bold")
    ax.set_xlim(0, 2.3)
    ax.set_ylim(-0.5, 2.68)
    ax.spines["left"].set_visible(False)
    ax.set_xticks([0, 0.5, 1, 1.5, 2], ["0¢", "0.5¢", "1¢", "1.5¢", "2¢"])
    ax.xaxis.grid(True, color="#e7e7e7", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_yticks([2, 1, 0], [n for _, n, _ in SETUPS])
    fig.text(1.75 / W, 0.14 / 3.3, "Black line: median.  Open circle: a run that needed a "
             "retry.", fontsize=8.5, color=INK2)
    save(fig, "08-cost-per-run.png")


def against_a_loop() -> None:
    fig, place = figure(3.4, "Against a hand-written loop: the same cost, a little slower",
                        "hiveloom compared with a 60-line loop that has the same check and tools. "
                        "Claude Haiku 5.5, 95% intervals.")
    pairs = [("invoices", "own", "base", "Invoices, rules in the prompt"),
             ("invoices", "own-code", "code", "Invoices, rules in code"),
             ("statements", "own", "base", "Statements, rules in the prompt"),
             ("statements", "own-code", "code", "Statements, rules in code")]
    for i, (key, name) in enumerate((("cost", "Cost"), ("seconds", "Time"))):
        ax = place(2.3 + i * 3.2, 0.62, 2.9, 1.75)
        ax.axvline(0, color=INK2, linewidth=1)
        for y, (task, loop, ours, _) in zip([3, 2, 1, 0], pairs, strict=True):
            mid, low, high = (100 * (v - 1) for v in ratio(
                pick(task, "claude-haiku-5-5", loop), pick(task, "claude-haiku-5-5", ours), key))
            clear = low > 0 or high < 0
            color = BLUE if clear else MUTED
            ax.plot([low, high], [y, y], color=color, linewidth=2, solid_capstyle="round")
            ax.scatter(mid, y, s=42, color=color, zorder=3)
            ax.text(mid, y + 0.2, f"{mid:+.0f}%".replace("-", "−"), ha="center", va="bottom",
                    fontsize=9, fontweight="bold" if clear else "normal",
                    bbox={"facecolor": "white", "linewidth": 0, "pad": 1})
        ax.set_xlim(-12, 26)
        ax.set_ylim(-0.4, 3.65)
        ax.spines["left"].set_visible(False)
        ax.set_xticks([-10, 0, 10, 20], ["−10%", "same", "+10%", "+20%"])
        ax.set_yticks([3, 2, 1, 0], [p[3] for p in pairs] if i == 0 else [""] * 4)
        ax.set_title(name, fontsize=9.5, color=INK2, loc="left", pad=6)
    fig.text(0.1 / W, 0.14 / 3.4, "Blue: the interval does not include zero. Grey: no difference "
             "we can measure.", fontsize=8.5, color=INK2)
    save(fig, "09-hiveloom-vs-loop.png")


def frontier_models() -> None:
    """Transcribed from the RESULTS.md files of the two suites."""
    height, size, step = 3.3, 0.24, 0.28
    fig, place = figure(height, "Opus 5 and Sonnet 5: wrong answers were silent until something "
                        "checked them", "Every run: 5 per row on the left, 6 on the right. "
                        "Only the check and its retry differ.")
    ax = canvas(place, height)
    arms = ["Opus 5, no check", "Opus 5, hiveloom", "Sonnet 5, no check", "Sonnet 5, hiveloom"]
    tasks = [("Summary and quotes (article-digest)", 1.75,
              [{"right": 4, "wrong": 1}, {"right": 5}, {"right": 4, "wrong": 1}, {"right": 5}]),
             ("Full page audit (page-audit)", 5.15,
              [{"right": 1, "wrong": 5}, {"right": 5, "flagged": 1},
               {"right": 3, "wrong": 3}, {"right": 5, "flagged": 1}])]
    ys = [1.86, 1.52, 1.04, 0.7]
    for y, arm in zip(ys, arms, strict=True):
        ax.text(0.1, y + size / 2, arm, fontsize=9.5, va="center")
    for name, x0, counts in tasks:
        ax.text(x0, 2.28, name, fontsize=9.5, color=INK2, va="center")
        for y, count in zip(ys, counts, strict=True):
            results = list(Counter(count).elements())
            for i, result in enumerate(results):
                cell(ax, x0 + i * step, y, size, result)
            ax.text(x0 + len(results) * step + 0.08, y + size / 2,
                    f"{count['right']} of {len(results)} right", fontsize=9, va="center")
    legend(ax, 0.2, [("right", "right"), ("flagged", "wrong, and flagged"),
                     ("wrong", "wrong, not flagged")])
    save(fig, "10-frontier-models.png")


for draw in (rules_in_code, every_run, cost_by_model, cost_per_run, against_a_loop,
             frontier_models):
    draw()
