"""Look up the company's records: suppliers, purchase orders, booked invoices."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from hiveloom.tools import tool

_DATA = Path(__file__).resolve().parents[1] / "data"


def _rows(name: str) -> list[dict]:
    text = (_DATA / f"{name}.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


def _plain(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return folded.lower()


@tool(description="Find suppliers by name, city or tax ID. Returns up to 5 matches, best first.")
def search_vendors(query: str) -> str:
    words = set(re.findall(r"[a-z0-9]+", _plain(query)))
    compact = re.sub(r"[^a-z0-9]", "", _plain(query))
    scored = []
    for row in _rows("vendors"):
        tax_id = re.sub(r"[^a-z0-9]", "", _plain(row["tax_id"]))
        names = set(re.findall(r"[a-z0-9]+", _plain(f"{row['legal_name']} {row['city']}")))
        score = len(words & names) + (10 if tax_id in compact else 0)
        if score:
            scored.append((-score, row["vendor_id"], row))
    keep = ("vendor_id", "legal_name", "city", "country", "tax_id")
    found = [{key: row[key] for key in keep} for _, _, row in sorted(scored, key=lambda s: s[:2])]
    return json.dumps({"matches": found[:5]}, ensure_ascii=False)


@tool(description="Get one supplier's full record: bank account, currency and payment terms.")
def get_vendor(vendor_id: str) -> str:
    for row in _rows("vendors"):
        if row["vendor_id"] == vendor_id.strip():
            return json.dumps(row, ensure_ascii=False)
    return json.dumps({"error": f"no supplier {vendor_id!r}"})


@tool(description="Get one purchase order: supplier, status, currency, total and amount invoiced.")
def get_purchase_order(po_number: str) -> str:
    for row in _rows("purchase_orders"):
        if row["po_number"] == po_number.strip().upper():
            return json.dumps(row)
    return json.dumps({"error": f"no purchase order {po_number!r}"})


@tool(description="List the invoices already booked for one supplier.")
def list_past_invoices(vendor_id: str) -> str:
    rows = [row for row in _rows("ledger") if row["vendor_id"] == vendor_id.strip()]
    keep = ("invoice_number", "invoice_date", "net_total")
    return json.dumps({"invoices": [{key: row[key] for key in keep} for row in rows]})
