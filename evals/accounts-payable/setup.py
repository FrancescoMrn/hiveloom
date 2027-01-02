#!/usr/bin/env python3
"""Build data/ and harnesses/ for both tasks, and check the checks. Offline.

    python setup.py

Each harness is built only through the hiveloom CLI, from tasks/<task>/. There
are two per task, with the same check and the same records:

  <task>-base   The rules are in the prompt. The model looks up, compares, decides.
  <task>-code   The rules are in a tool. The model reads the document, code does the rest.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
HIVELOOM = pathlib.Path(sys.executable).with_name("hiveloom")
os.environ.setdefault("HIVELOOM_HOME", str(ROOT / ".home"))

TASKS = ("invoices", "statements")
# The same for every arm.
EFFORT, MAX_TOKENS, MAX_TURNS, RETRIES = "medium", 16000, 30, 2


def task(name: str):
    return importlib.import_module(f"tasks.{name}")


def output_format(name: str, variant: str) -> dict:
    """The structured-output setting. In the code variant a tool writes the record."""
    if variant == "code":
        return {}
    fields = task(name).FIELDS
    schema = {"type": "object", "additionalProperties": False, "required": list(fields),
              "properties": fields}
    return {"format": {"type": "json_schema", "schema": schema}}


def load_check(name: str):
    path = ROOT / "harnesses" / f"{name}-base" / "validators" / "check_record.py"
    spec = importlib.util.spec_from_file_location(f"check_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate


def hiveloom(*args: str) -> dict:
    done = subprocess.run([str(HIVELOOM), *args, "--json"], capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"hiveloom {' '.join(args)[:80]}\n{done.stdout}{done.stderr}")
    return json.loads(done.stdout)


def write_data(name: str) -> None:
    out = ROOT / "data" / name
    out.mkdir(parents=True, exist_ok=True)
    for file, rows in importlib.import_module(f"tasks.{name}.build_data").build().items():
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        (out / f"{file}.jsonl").write_text(text, encoding="utf-8")


def build_harness(name: str, variant: str) -> None:
    about, source = task(name), ROOT / "tasks" / name
    written = source / "code" if variant == "code" else source  # its prompt and tools
    target = ROOT / "harnesses" / f"{name}-{variant}"
    if target.exists():
        shutil.rmtree(target)
    where = ("--dir", str(target))
    hiveloom("init", str(target), "--name", name, "--task", about.TASK)
    for part in (written / "tools", source / "validators"):
        shutil.copytree(part, target / part.name, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
    (target / "data").mkdir()
    for records in about.RECORDS:
        shutil.copy(ROOT / "data" / name / f"{records}.jsonl", target / "data")
    hiveloom("trust", str(target))
    hiveloom("set", "system_prompt", "--file", str(written / "prompt.txt"), *where)
    for tool, description in (about.CODE_TOOLS if variant == "code" else about.TOOLS).items():
        hiveloom("add", "tool", "--code", f"tools/records.py:{tool}",
                 "--description", description, *where)
    hiveloom("add", "validator", "--code", "validators/check_record.py:validate",
             "--description", "The result agrees with the input and with our records.", *where)
    for path, value in {
        "model": "claude/claude-haiku-5-5", "model.max_tokens": MAX_TOKENS,
        "model.reasoning": EFFORT,
        "model.params": json.dumps({"output_config": output_format(name, variant)}),
        "loop.max_turns": MAX_TURNS, "loop.require_verification": "true",
        "verify.on_fail.action": "retry_with_feedback", "verify.on_fail.max_retries": RETRIES,
        "context.max_input_tokens": 200000,
    }.items():
        hiveloom("set", path, str(value), *where)
    hiveloom("trust", str(target))
    hiveloom("validate", str(target))


def self_check(name: str) -> None:
    """Every right answer must pass the check, and broken ones must not."""
    validate, right, refused = load_check(name), 0, 0
    for path in sorted((ROOT / "data" / name).glob("cases-*.jsonl")):
        for line in path.read_text("utf-8").splitlines():
            case = json.loads(line)
            gold, context = case["expected"], {"input": case["input"]}
            verdict = validate(json.dumps(gold), context)
            assert verdict["passed"], (name, case["id"], verdict["feedback"])
            right += 1
            for bad in ("", "{}", *map(json.dumps, task(name).broken(gold))):
                assert not validate(bad, context)["passed"], (name, case["id"], bad[:200])
                refused += 1
    print(f"{name}: {right} right answers pass the check, {refused} broken ones fail it")


if __name__ == "__main__":
    for task_name in TASKS:
        write_data(task_name)
        for kind in ("base", "code"):
            build_harness(task_name, kind)
        self_check(task_name)
