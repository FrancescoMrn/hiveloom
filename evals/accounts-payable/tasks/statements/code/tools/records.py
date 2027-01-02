"""Reconcile one statement with the books: the matching and the sums, as code."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from hiveloom.tools import ToolResult, tool

_DATA = Path(__file__).resolve().parents[1] / "data"


def _squash(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text.lower())


def _cents(value: float) -> int:
    return round(float(value) * 100)


def _error(message: str) -> ToolResult:
    return ToolResult(content=message, is_error=True)


def _compare(statement: dict[str, tuple[str, int]], rows: list[dict]) -> list[dict]:
    booked: dict[str, list[dict]] = {}
    for row in rows:
        booked.setdefault(_squash(row["document"]), []).append(row)
    found = []

    def note(document: str, code: str, cents: int) -> None:
        found.append({"document": document, "code": code, "amount": cents / 100})

    for key, (document, cents) in statement.items():
        ours = booked.get(key, [])
        unpaid = [_cents(row["amount"]) for row in ours if row["status"] == "open"]
        if not ours:
            note(document, "NOT_BOOKED", cents)
        elif not unpaid:
            note(document, "PAID_IN_BOOKS", cents)
        elif len(unpaid) > 1:
            note(document, "BOOKED_TWICE", -unpaid[-1])
        elif unpaid[0] != cents:
            note(document, "AMOUNT_DIFFERS", cents - unpaid[0])
    for key, ours in booked.items():
        if key not in statement:
            for row in ours:
                if row["status"] == "open":
                    note(row["document"], "NOT_ON_STATEMENT", -_cents(row["amount"]))
    return sorted(found, key=lambda item: item["document"])


@tool(description="Compare a supplier's open items with our books and file the result.")
def reconcile(account: str, statement_date: str, currency: str, statement_balance: float,
              open_items: str) -> ToolResult:
    lines = (_DATA / "books.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [row for row in map(json.loads, lines) if row["account"] == account.strip()]
    if not rows:
        return _error(f"We have no account {account!r}.")
    statement: dict[str, tuple[str, int]] = {}
    try:
        dt.date.fromisoformat(statement_date)
        for line in filter(str.strip, open_items.splitlines()):
            document, amount = line.strip().rsplit(" ", 1)
            statement[_squash(document)] = (document.strip(), _cents(float(amount)))
    except ValueError as exc:
        return _error(f"A value could not be read: {exc}")
    # A copying error cannot get past this: the lines must add up to the printed balance.
    total = sum(cents for _, cents in statement.values())
    if total != _cents(statement_balance):
        return _error(f"The {len(statement)} open items add up to {total / 100:.2f}, not to the "
                      f"balance {statement_balance:.2f}. An item is missing, extra or miscopied.")
    result = {
        "account": account.strip(), "statement_date": statement_date, "currency": currency,
        "statement_balance": statement_balance,
        "books_balance": sum(_cents(r["amount"]) for r in rows if r["status"] == "open") / 100,
        "discrepancies": _compare(statement, rows),
    }
    return ToolResult(content=json.dumps(result, ensure_ascii=False), terminate=True)
