"""Check one reconciliation against the statement text and the company's books.

The rule every accountant uses: the discrepancies must add up to the
difference between the two balances. The check also confirms each entry
against the books. It never sees the right answer, and it does not say which
document is missing, only how much is still unexplained.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

_DATA = Path(__file__).resolve().parents[1] / "data"
_FIELDS = ("account", "statement_date", "currency", "statement_balance", "books_balance",
           "discrepancies")
_CODES = ("NOT_BOOKED", "NOT_ON_STATEMENT", "AMOUNT_DIFFERS", "PAID_IN_BOOKS", "BOOKED_TWICE")


def _squash(text: Any) -> str:
    return re.sub(r"[^0-9a-z]", "", str(text).lower())


def _cents(value: Any) -> int:
    return round(float(value) * 100)


def _entry_problem(code: str, cents: int, booked: list[dict], on_statement: bool) -> str:
    """What is wrong with one entry, going by our books. Empty if nothing is."""
    unpaid = [_cents(row["amount"]) for row in booked if row["status"] == "open"]
    if code == "NOT_BOOKED" and booked:
        return "it is in our books"
    if code != "NOT_BOOKED" and not booked:
        return "it is not in our books"
    if code == "PAID_IN_BOOKS" and unpaid:
        return "it is open in our books"
    if code in ("NOT_ON_STATEMENT", "AMOUNT_DIFFERS", "BOOKED_TWICE") and not unpaid:
        return "it is not open in our books"
    if code == "BOOKED_TWICE" and len(unpaid) < 2:
        return "it is booked once"
    if code in ("NOT_ON_STATEMENT", "BOOKED_TWICE") and cents != -unpaid[-1]:
        return f"the amount should be minus our amount, {-unpaid[-1] / 100:.2f}"
    if code == "AMOUNT_DIFFERS" and cents == 0:
        return "the amounts are the same"
    if code != "NOT_ON_STATEMENT" and not on_statement:
        return "it is not on the statement"
    return ""


def problems_with(record: Any, statement: str) -> list[str]:
    if not isinstance(record, dict) or set(record) != set(_FIELDS):
        return [f"The result needs exactly these fields: {', '.join(_FIELDS)}."]
    lines = (_DATA / "books.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [row for row in map(json.loads, lines) if row["account"] == record["account"]]
    if not rows or str(record["account"]) not in statement:
        return ["account is not the account number on the statement."]
    problems = []
    try:
        dt.date.fromisoformat(record["statement_date"])
        balance, books = _cents(record["statement_balance"]), _cents(record["books_balance"])
        entries = [(str(e["document"]), e["code"], _cents(e["amount"]))
                   for e in record["discrepancies"]]
    except (TypeError, ValueError, KeyError):
        return ["Dates must be YYYY-MM-DD, amounts numbers, and every discrepancy needs "
                "document, code and amount."]
    open_total = sum(_cents(row["amount"]) for row in rows if row["status"] == "open")
    if books != open_total:
        problems.append("books_balance is not the open_total of our books.")
    digits = re.sub(r"\D", "", str(abs(balance)))
    if digits not in re.sub(r"(?<=\d)[.,' ](?=\d)", "", statement):
        problems.append("statement_balance is not printed on the statement.")

    text, by_number = _squash(statement), {}
    for row in rows:
        by_number.setdefault(_squash(row["document"]), []).append(row)
    if len({_squash(number) for number, _, _ in entries}) != len(entries):
        problems.append("A document is listed more than once.")
    for number, code, cents in entries:
        if code not in _CODES:
            problems.append(f"{number}: the code must be one of {', '.join(_CODES)}.")
            continue
        key = _squash(number)
        wrong = _entry_problem(code, cents, by_number.get(key, []), key in text)
        if wrong:
            problems.append(f"{number}: {code} is wrong, {wrong}.")
    left = balance - open_total - sum(cents for _, _, cents in entries)
    if left:
        problems.append(
            f"The discrepancies do not add up: {left / 100:.2f} of the difference of "
            f"{(balance - open_total) / 100:.2f} is unexplained.")
    return problems


def validate(run_output: str, run_context: dict[str, Any]) -> dict[str, Any]:
    try:
        record = json.loads(run_output)
    except (json.JSONDecodeError, TypeError):
        return {"passed": False, "feedback": "Reply with the result as one JSON object only."}
    problems = problems_with(record, str(run_context.get("input", "")))
    return {"passed": not problems, "feedback": " ".join(problems)}
