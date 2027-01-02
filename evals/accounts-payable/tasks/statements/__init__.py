"""One supplier statement reconciled against the books."""

TASK = "Reconcile one supplier statement of account against our books."
RECORDS = ("books",)
TOOLS = {"get_books": "Get our booked documents for one supplier account, 20 per page."}
CODE_TOOLS = {"reconcile": "Compare a supplier's open items with our books and file the result."}
_CODES = ["NOT_BOOKED", "NOT_ON_STATEMENT", "AMOUNT_DIFFERS", "PAID_IN_BOOKS", "BOOKED_TWICE"]
_TEXT, _NUMBER = {"type": "string"}, {"type": "number"}
_ENTRY = {"document": _TEXT, "code": {"type": "string", "enum": _CODES}, "amount": _NUMBER}
FIELDS = {
    "account": _TEXT, "statement_date": _TEXT, "currency": _TEXT, "statement_balance": _NUMBER,
    "books_balance": _NUMBER,
    "discrepancies": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": list(_ENTRY),
        "properties": _ENTRY}},
}


def broken(gold: dict) -> list[dict]:
    """Answers the check must refuse."""
    rest = gold["discrepancies"][1:]
    return [{**gold, "discrepancies": rest}, {**gold, "discrepancies": []},
            {**gold, "books_balance": gold["books_balance"] + 1}]
