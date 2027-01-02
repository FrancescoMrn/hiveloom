"""Check one invoice record against the invoice text and the company's records.

This is the check a careful team would write for production. It knows the
company's rules and records, and it never sees the right answer. So it catches
a record that contradicts the books or itself, and it cannot catch, for
example, a due date that is wrong but plausible.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

_DATA = Path(__file__).resolve().parents[1] / "data"
_FIELDS = (
    "vendor_id", "invoice_number", "invoice_date", "due_date", "currency", "net_total",
    "vat_total", "gross_total", "po_number", "decision", "hold_reasons",
)
_CODES = {
    "DUPLICATE", "BANK_MISMATCH", "TOTALS_MISMATCH", "PO_INVALID", "PO_CLOSED",
    "CURRENCY_MISMATCH", "OVER_PO",
}


def _rows(name: str) -> list[dict]:
    text = (_DATA / f"{name}.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


def _squash(text: Any) -> str:
    return re.sub(r"[^0-9a-z]", "", str(text).lower())


def _printed_amounts(text: str) -> set[int]:
    """Every amount in the text, in cents, whatever the thousands separator."""
    found = re.findall(r"\d{1,3}(?:[.,' \u00a0]\d{3})*[.,]\d{2}(?!\d)|\d+[.,]\d{2}(?!\d)", text)
    return {int(re.sub(r"\D", "", amount)) for amount in found}


def _cents(value: float) -> int:
    return round(float(value) * 100)


def problems_with(record: Any, invoice: str) -> list[str]:
    if not isinstance(record, dict) or set(record) != set(_FIELDS):
        return [f"The record needs exactly these fields: {', '.join(_FIELDS)}."]
    problems: list[str] = []

    reasons = record["hold_reasons"]
    if not isinstance(reasons, list) or not set(reasons) <= _CODES:
        return [f"hold_reasons may only contain: {', '.join(sorted(_CODES))}."]
    if record["decision"] != ("hold" if reasons else "approve"):
        problems.append('decision must be "hold" when there are hold reasons, else "approve".')

    try:
        issued = dt.date.fromisoformat(record["invoice_date"])
        if dt.date.fromisoformat(record["due_date"]) < issued:
            problems.append("due_date is before invoice_date.")
    except (TypeError, ValueError):
        problems.append("invoice_date and due_date must be real dates, YYYY-MM-DD.")
    try:
        net, vat, gross = (_cents(record[k]) for k in ("net_total", "vat_total", "gross_total"))
    except (TypeError, ValueError):
        return [*problems, "net_total, vat_total and gross_total must be numbers."]

    text = _squash(invoice)
    amounts = _printed_amounts(invoice)
    for name, value in (("net_total", net), ("gross_total", gross)):
        if value not in amounts:
            problems.append(f"{name} {value / 100:.2f} is not printed on the invoice.")
    if _squash(record["invoice_number"]) not in text:
        problems.append("invoice_number is not printed on the invoice.")

    vendor = next((v for v in _rows("vendors") if v["vendor_id"] == record["vendor_id"]), None)
    if vendor is None:
        return [*problems, f"There is no supplier {record['vendor_id']!r} in our records."]
    if _squash(vendor["tax_id"]) not in text:
        return [*problems, f"The tax ID of {vendor['legal_name']} is not on this invoice: "
                           "it is the wrong supplier."]

    # The rules, applied to what the record itself says.
    expected: dict[str, str] = {}
    booked = {_squash(r["invoice_number"]) for r in _rows("ledger")
              if r["vendor_id"] == vendor["vendor_id"]}
    if _squash(record["invoice_number"]) in booked:
        expected["DUPLICATE"] = "this number is already booked for this supplier"
    if _squash(vendor["bank_account"]) not in text:
        expected["BANK_MISMATCH"] = "the bank account in our records is not on the invoice"
    if abs(net + vat - gross) > 2:
        expected["TOTALS_MISMATCH"] = "net_total plus vat_total is not gross_total"
    number = record["po_number"]
    if number is not None and _squash(number) not in text:
        problems.append("po_number is not printed on the invoice.")
    order = next((o for o in _rows("purchase_orders") if o["po_number"] == number), None)
    if order is None or order["vendor_id"] != vendor["vendor_id"]:
        expected["PO_INVALID"] = "there is no such order for this supplier"
    else:
        if order["status"] == "closed":
            expected["PO_CLOSED"] = "the order is closed"
        if order["currency"] != record["currency"]:
            expected["CURRENCY_MISMATCH"] = f"the order is in {order['currency']}"
        elif (_cents(order["already_invoiced_net"]) + net) * 100 > _cents(order["total_net"]) * 102:
            expected["OVER_PO"] = "the order total is exceeded by more than 2%"
    for code in sorted(set(expected) - set(reasons)):
        problems.append(f"{code} is missing: {expected[code]}.")
    for code in sorted(set(reasons) - set(expected)):
        problems.append(f"{code} does not apply according to our records.")
    return problems


def validate(run_output: str, run_context: dict[str, Any]) -> dict[str, Any]:
    try:
        record = json.loads(run_output)
    except (json.JSONDecodeError, TypeError):
        return {"passed": False, "feedback": "Reply with the record as one JSON object only."}
    problems = problems_with(record, str(run_context.get("input", "")))
    return {"passed": not problems, "feedback": " ".join(problems)}
