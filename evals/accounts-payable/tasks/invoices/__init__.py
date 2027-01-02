"""One supplier invoice into one checked accounts-payable record."""

TASK = "Turn one supplier invoice into one checked accounts-payable record."
RECORDS = ("vendors", "purchase_orders", "ledger")
TOOLS = {
    "search_vendors": "Find suppliers by name, city or tax ID. Returns up to 5 matches.",
    "get_vendor": "Get one supplier's full record: bank account, currency and payment terms.",
    "get_purchase_order": "Get one purchase order: supplier, status, currency and amounts.",
    "list_past_invoices": "List the invoices already booked for one supplier.",
}
CODE_TOOLS = {"file_invoice": "Check one invoice against our records and file it."}
_CODES = ["DUPLICATE", "BANK_MISMATCH", "TOTALS_MISMATCH", "PO_INVALID", "PO_CLOSED",
          "CURRENCY_MISMATCH", "OVER_PO"]
_TEXT, _NUMBER = {"type": "string"}, {"type": "number"}
FIELDS = {
    "vendor_id": _TEXT, "invoice_number": _TEXT, "invoice_date": _TEXT, "due_date": _TEXT,
    "currency": _TEXT, "net_total": _NUMBER, "vat_total": _NUMBER, "gross_total": _NUMBER,
    "po_number": {"type": ["string", "null"]},
    "decision": {"type": "string", "enum": ["approve", "hold"]},
    "hold_reasons": {"type": "array", "items": {"type": "string", "enum": _CODES}},
}


def broken(gold: dict) -> list[dict]:
    """Answers the check must refuse."""
    reasons = sorted({*gold["hold_reasons"]} ^ {"DUPLICATE"})
    return [
        {**gold, "hold_reasons": reasons, "decision": "hold" if reasons else "approve"},
        {**gold, "gross_total": gold["gross_total"] + 1},
        {**gold, "vendor_id": "V-1"},
    ]
