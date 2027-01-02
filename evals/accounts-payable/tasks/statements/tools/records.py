"""Read the company's books for one supplier account."""

from __future__ import annotations

import json
from pathlib import Path

from hiveloom.tools import tool

_DATA = Path(__file__).resolve().parents[1] / "data"
_PAGE = 20


@tool(description="Get our booked documents for one supplier account, 20 per page.")
def get_books(account: str, page: int = 1) -> str:
    lines = (_DATA / "books.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [row for row in map(json.loads, lines) if row["account"] == account.strip()]
    if not rows:
        return json.dumps({"error": f"no account {account!r}"})
    keep = ("document", "date", "amount", "status")
    shown = rows[(page - 1) * _PAGE: page * _PAGE]
    return json.dumps({
        "page": page, "pages": -(-len(rows) // _PAGE),
        "open_total": round(sum(row["amount"] for row in rows if row["status"] == "open"), 2),
        "documents": [{key: row[key] for key in keep} for row in shown],
    })
