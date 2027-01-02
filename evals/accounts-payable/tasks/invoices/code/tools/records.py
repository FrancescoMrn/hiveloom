"""File one invoice: everything that is a lookup, a rule or a sum, as code."""

from __future__ import annotations

import calendar
import datetime as dt
import json
import re
from pathlib import Path

from hiveloom.tools import ToolResult, tool

_DATA = Path(__file__).resolve().parents[1] / "data"


def _rows(name: str) -> list[dict]:
    text = (_DATA / f"{name}.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


def _squash(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text.lower())


def _cents(value: float) -> int:
    return round(value * 100)


def _due(issued: dt.date, printed: str, term_days: int, terms: dict) -> dt.date:
    if printed:
        return dt.date.fromisoformat(printed)
    if term_days:
        return issued + dt.timedelta(days=term_days)
    due = issued + dt.timedelta(days=terms["days"])
    if terms["end_of_month"]:
        due = due.replace(day=calendar.monthrange(due.year, due.month)[1])
    return due


def _hold_reasons(vendor: dict, invoice_number: str, bank_account: str, currency: str,
                  net: int, vat: int, gross: int, po_number: str) -> list[str]:
    reasons = []
    if any(row["vendor_id"] == vendor["vendor_id"]
           and _squash(row["invoice_number"]) == _squash(invoice_number)
           for row in _rows("ledger")):
        reasons.append("DUPLICATE")
    if _squash(bank_account) != _squash(vendor["bank_account"]):
        reasons.append("BANK_MISMATCH")
    if abs(net + vat - gross) > 2:
        reasons.append("TOTALS_MISMATCH")
    order = next((o for o in _rows("purchase_orders") if o["po_number"] == po_number), None)
    if order is None or order["vendor_id"] != vendor["vendor_id"]:
        return [*reasons, "PO_INVALID"]
    if order["status"] == "closed":
        reasons.append("PO_CLOSED")
    if order["currency"] != currency:
        reasons.append("CURRENCY_MISMATCH")
    elif (_cents(order["already_invoiced_net"]) + net) * 100 > _cents(order["total_net"]) * 102:
        reasons.append("OVER_PO")
    return reasons


@tool(description="Check one invoice against our records and file it.")
def file_invoice(tax_id: str, bank_account: str, invoice_number: str, invoice_date: str,
                 due_date: str, term_days: int, currency: str, net_total: float,
                 vat_total: float, gross_total: float, po_number: str) -> ToolResult:
    vendor = next((v for v in _rows("vendors") if _squash(v["tax_id"]) == _squash(tax_id)), None)
    if vendor is None:
        return ToolResult(content=f"No supplier has the tax ID {tax_id!r}.", is_error=True)
    try:
        issued = dt.date.fromisoformat(invoice_date)
        due = _due(issued, due_date, term_days, vendor["payment_terms"])
    except ValueError as exc:
        return ToolResult(content=f"Dates must be YYYY-MM-DD: {exc}", is_error=True)
    number = po_number.strip().upper()
    reasons = _hold_reasons(vendor, invoice_number, bank_account, currency, _cents(net_total),
                            _cents(vat_total), _cents(gross_total), number)
    record = {
        "vendor_id": vendor["vendor_id"], "invoice_number": invoice_number,
        "invoice_date": invoice_date, "due_date": due.isoformat(), "currency": currency,
        "net_total": net_total, "vat_total": vat_total, "gross_total": gross_total,
        "po_number": number or None, "decision": "hold" if reasons else "approve",
        "hold_reasons": sorted(reasons),
    }
    return ToolResult(content=json.dumps(record, ensure_ascii=False), terminate=True)
