#!/usr/bin/env python3
"""Run the arms live. Needs ANTHROPIC_API_KEY. Resumable, and stops at --cap USD.

    python run.py --task statements --split test --models haiku,sonnet,opus --cap 15

Two kinds of run:

  own       A plain Anthropic SDK loop. Its first answer is the "model alone"
            arm; the answer after the same check and retries is the "model +
            own check" arm. One run gives both, so they differ only by the check.
  own-code  The same loop with the prompt and tool of harnesses/<task>-code.
  base      The harness in harnesses/<task>-base, run by hiveloom. Any other arm name
            is harnesses/<task>-<name>.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent
os.environ.setdefault("HIVELOOM_HOME", str(ROOT / ".home"))
sys.path.insert(0, str(ROOT))

import anthropic  # noqa: E402
from setup import (  # noqa: E402
    EFFORT,
    MAX_TOKENS,
    MAX_TURNS,
    RETRIES,
    TASKS,
    load_check,
    output_format,
)

from hiveloom import load_spec, run_harness  # noqa: E402
from hiveloom.models.fake import FakeModelProvider  # noqa: E402
from hiveloom.models.provider import ToolCall, Usage  # noqa: E402
from hiveloom.tools.registry import ToolRegistry, build_registry  # noqa: E402

MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6"}
_CACHE = {"type": "ephemeral"}
_price = FakeModelProvider([]).estimated_cost  # hiveloom's price table, for every arm


def once(text: str) -> str:
    """The document with a reference line no other run has.

    Runs on the same document would otherwise read each other's prompt cache,
    and whichever arm ran second would look cheaper. In production a document
    arrives once. Letters only, so the line can never match a number.
    """
    return "Ref " + "".join(random.choices("bcdfghjklm", k=16)) + "\n\n" + text


def tokens(usage: Usage) -> dict[str, int]:
    return {"in": usage.input_tokens, "out": usage.output_tokens,
            "cache_read": usage.cache_read_tokens, "cache_write": usage.cache_write_tokens}


def own_run(client: anthropic.Anthropic, spec, registry: ToolRegistry, model: str,
            text_in: str, validate, form: dict, effort: str) -> dict:
    """The loop you would write yourself, with the same requests hiveloom sends."""
    system = [{"type": "text", "text": spec.system_prompt, "cache_control": _CACHE}]
    tools = registry.anthropic_payload()
    tools[-1] = {**tools[-1], "cache_control": _CACHE}
    messages: list[dict] = [{"role": "user", "content": text_in}]
    calls, retries, started, first, used = 0, 0, time.monotonic(), None, Usage()
    text, status = "", "max_turns"
    while calls < MAX_TURNS:
        last = messages[-1]
        blocks = last["content"]
        if isinstance(blocks, str):
            blocks = [{"type": "text", "text": blocks}]
        sent = [*messages[:-1],
                {**last, "content": [*blocks[:-1], {**blocks[-1], "cache_control": _CACHE}]}]
        reply = client.messages.create(
            model=model, max_tokens=MAX_TOKENS, system=system, tools=tools, messages=sent,
            thinking={"type": "adaptive"}, output_config={"effort": effort, **form})
        if not reply.model.startswith(model):
            raise RuntimeError(f"asked for {model}, served by {reply.model}")
        calls += 1
        usage = reply.usage
        used.input_tokens += usage.input_tokens
        used.output_tokens += usage.output_tokens
        used.cache_read_tokens += usage.cache_read_input_tokens or 0
        used.cache_write_tokens += usage.cache_creation_input_tokens or 0
        messages.append({"role": "assistant",
                         "content": [b.model_dump(exclude_none=True) for b in reply.content]})
        wanted = [b for b in reply.content if b.type == "tool_use"]
        if reply.stop_reason == "tool_use" and wanted:
            done = [registry.dispatch(ToolCall(id=b.id, name=b.name, input=dict(b.input)))
                    for b in wanted]
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": b.id, "content": result.content,
                 "is_error": result.is_error}
                for b, result in zip(wanted, done, strict=True)]})
            if not all(result.terminate for result in done):
                continue
            text = done[-1].content  # a tool wrote the record: no further model call
        else:
            text = "".join(b.text for b in reply.content if b.type == "text")
        verdict = validate(text, {"input": text_in})
        if first is None:
            first = {"output": text, "cost_usd": _price(used, model, "claude"), "calls": calls,
                     "seconds": round(time.monotonic() - started, 2),
                     "stop_reason": reply.stop_reason}
        if verdict["passed"] or retries == RETRIES:
            status = "success" if verdict["passed"] else "verify_failed"
            break
        retries += 1
        messages.append({"role": "user", "content": (
            f"Verification failed:\n{verdict['feedback']}\nRevise your answer and try again.")})
    return {"status": status, "output": text, "cost_usd": _price(used, model, "claude"),
            "calls": calls, "tokens": tokens(used), "retries": retries,
            "seconds": round(time.monotonic() - started, 2), "first": first}


def hiveloom_run(harness: pathlib.Path, model: str, text_in: str) -> dict:
    result = run_harness(harness, text_in, literal_input=True, model_override=model)
    if result.status == "error":
        raise RuntimeError(f"{result.failure_kind}: {result.reason}"[:400])
    served = result.execution.effective_model or ""
    if not served.startswith(model):
        raise RuntimeError(f"asked for {model}, served by {served}")
    return {"status": result.status, "output": result.output, "cost_usd": result.cost_usd,
            "calls": len(result.provider_calls), "tokens": tokens(result.execution.usage),
            "retries": max(0, result.execution.verification.attempts - 1),
            "seconds": round(result.duration_seconds, 2), "run_id": result.run_id}


def read(path: pathlib.Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()] \
        if path.exists() else []


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--task", choices=TASKS, required=True)
    ap.add_argument("--split", default="dev")
    ap.add_argument("--arms", default="own,base", help="own, base, or another harness")
    ap.add_argument("--models", default="haiku")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--effort", default=EFFORT, help="another reasoning effort, own arms only")
    ap.add_argument("--limit", type=int, default=0, help="only the first N cases")
    ap.add_argument("--cap", type=float, default=15.0, help="USD, over everything in results/")
    ap.add_argument("--concurrency", type=int, default=8)
    args = ap.parse_args()
    if args.effort != EFFORT and not set(args.arms.split(",")) <= {"own", "own-code"}:
        ap.error("a harness carries its own effort; --effort is for own and own-code")

    results = ROOT / "results" / "runs"
    results.mkdir(parents=True, exist_ok=True)
    name = f"{args.task}-{args.split}" + (f"-{args.effort}" if args.effort != EFFORT else "")
    out_path, err_path = results / f"{name}.jsonl", results / "errors.jsonl"
    spent = sum(r["cost_usd"] for p in results.parent.rglob("*.jsonl") if p != err_path
                for r in read(p))
    done = {(r["arm"], r["model"], r["case"], r["rep"]) for r in read(out_path)}
    cases = read(ROOT / "data" / args.task / f"cases-{args.split}.jsonl")
    if args.limit:
        cases = cases[: args.limit]
    todo = [(arm, m, c, rep) for rep in range(1, args.reps + 1) for c in cases
            for m in args.models.split(",") for arm in args.arms.split(",")
            if (arm, MODELS[m], c["id"], rep) not in done]

    client = anthropic.Anthropic(max_retries=5)
    validate = load_check(args.task)
    own = {}  # arm -> (harness folder, its spec, its structured-output setting)
    for arm, variant in (("own", "base"), ("own-code", "code")):
        folder = ROOT / "harnesses" / f"{args.task}-{variant}"
        own[arm] = (folder, load_spec(folder), output_format(args.task, variant))
    lock, state = threading.Lock(), {"spent": spent, "ok": 0, "errors": 0}

    def one(job) -> None:
        arm, short, case, rep = job
        if state["spent"] >= args.cap:
            return
        model = MODELS[short]
        try:
            if arm in own:
                folder, spec, form = own[arm]
                row = own_run(client, spec, build_registry(spec, folder), model,
                              once(case["input"]), validate, form, args.effort)
            else:
                row = hiveloom_run(ROOT / "harnesses" / f"{args.task}-{arm}", model,
                                   once(case["input"]))
        except Exception as exc:  # noqa: BLE001 - never score a plumbing failure as an answer
            with lock, err_path.open("a") as f:
                state["errors"] += 1
                f.write(json.dumps({"arm": arm, "model": model, "case": case["id"], "rep": rep,
                                    "error": f"{type(exc).__name__}: {exc}"[:500]}) + "\n")
            return
        row = {"arm": arm, "model": model, "case": case["id"], "rep": rep, **row}
        with lock, out_path.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            state["spent"] += row["cost_usd"]
            state["ok"] += 1

    started = time.monotonic()
    with ThreadPoolExecutor(args.concurrency) as pool:
        list(pool.map(one, todo))
    left = len(todo) - state["ok"] - state["errors"]
    print(f"{state['ok']} runs, {state['errors']} errors, {left} not started, "
          f"{time.monotonic() - started:.0f}s, ${state['spent']:.3f} spent in total")


if __name__ == "__main__":
    main()
