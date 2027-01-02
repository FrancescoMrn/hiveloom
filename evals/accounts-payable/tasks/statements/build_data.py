"""Generate the statements task: a supplier's list of open items against our books.

Seeded and synthetic, like the invoices task. The discrepancies are planted, so
the right answer is known, and the amounts are checked to add up.
"""

from __future__ import annotations

import datetime as dt
import random

from tasks.invoices.build_data import COUNTRIES, VENDORS, L, build_vendors, money, reformat

# Cases, seed, and size. The "long" splits are the same task at five times the length.
SPLITS = {"dev": (16, 101, 1), "train": (32, 211, 1), "test": (50, 307, 1),
          "long-dev": (10, 401, 5), "long-train": (24, 503, 5), "long-test": (40, 601, 5)}
TITLES = {
    "en": ("STATEMENT OF ACCOUNT", "Open items as of", "Balance due to us", "Credit note",
           "Already settled this month, for information only"),
    "it": ("ESTRATTO CONTO", "Partite aperte al", "Saldo a nostro favore", "Nota di credito",
           "Già saldate questo mese, solo per informazione"),
    "de": ("KONTOAUSZUG", "Offene Posten per", "Saldo zu unseren Gunsten", "Gutschrift",
           "Diesen Monat bereits ausgeglichen, nur zur Information"),
    "fr": ("RELEVÉ DE COMPTE", "Postes ouverts au", "Solde en notre faveur", "Avoir",
           "Déjà réglées ce mois-ci, pour information"),
    "es": ("EXTRACTO DE CUENTA", "Partidas abiertas a", "Saldo a nuestro favor", "Abono",
           "Ya liquidadas este mes, solo a título informativo"),
    "nl": ("REKENINGOVERZICHT", "Openstaande posten per", "Saldo in ons voordeel", "Creditnota",
           "Deze maand al voldaan, alleen ter informatie"),
}


def swap_digits(cents: int, rng: random.Random) -> int:
    """The same amount with two neighbouring digits swapped, as in a typing error."""
    digits = list(str(cents))
    spots = [i for i in range(len(digits) - 1)
             if digits[i] != digits[i + 1] and not (i == 0 and digits[1] == "0")]
    if not spots:
        return cents + 100
    i = rng.choice(spots)
    digits[i], digits[i + 1] = digits[i + 1], digits[i]
    return int("".join(digits))


def make_case(rng: random.Random, case_id: str, vendor: dict, form: str,
              account: str, size: int) -> tuple[dict, list]:
    lang, currency, _, style, numeric = COUNTRIES[vendor["country"]]
    day = dt.date(2026, rng.randrange(4, 12), 28)
    serial = rng.randrange(120, 4000)

    def number() -> str:
        nonlocal serial
        serial += rng.randrange(1, 14)
        return form.format(serial)

    def document() -> dict:
        credit = rng.random() < .12
        cents = rng.randrange(1500, 60000) if credit else rng.randrange(4000, 900000)
        return {"number": number(), "date": day - dt.timedelta(days=rng.randrange(3, 85)),
                "cents": -cents if credit else cents}

    def book(doc: dict, *, cents: int | None = None, paid: bool = False,
             label: str | None = None) -> dict:
        typed = label or (reformat(doc["number"], rng) if rng.random() < .3 else doc["number"])
        return {"account": account, "document": typed, "date": doc["date"].isoformat(),
                "amount": (doc["cents"] if cents is None else cents) / 100,
                "status": "paid" if paid else "open"}

    statement, books, found = [], [], []

    def note(doc: dict, code: str, cents: int) -> None:
        found.append({"document": doc["number"], "code": code, "amount": cents / 100})

    for _ in range(size * rng.randrange(20, 36)):  # agreed by both sides
        doc = document()
        statement.append(doc)
        books.append(book(doc))
    planted = rng.choices(
        ["NOT_BOOKED", "NOT_ON_STATEMENT", "AMOUNT_DIFFERS", "PAID_IN_BOOKS", "BOOKED_TWICE"],
        [.22, .22, .26, .18, .12], k=size * rng.randrange(3, 9))
    for code in planted:
        doc = document()
        if code == "NOT_BOOKED":
            statement.append(doc)
            note(doc, code, doc["cents"])
        elif code == "NOT_ON_STATEMENT":
            books.append(book(doc, label=doc["number"]))
            note(doc, code, -doc["cents"])
        elif code == "AMOUNT_DIFFERS":
            other = swap_digits(abs(doc["cents"]), rng) * (1 if doc["cents"] > 0 else -1)
            statement.append(doc)
            books.append(book(doc, cents=other))
            note(doc, code, doc["cents"] - other)
        elif code == "PAID_IN_BOOKS":
            statement.append(doc)
            books.append(book(doc, paid=True))
            note(doc, code, doc["cents"])
        else:
            statement.append(doc)
            books += [book(doc, label=doc["number"]), book(doc, label=reformat(doc["number"], rng))]
            note(doc, code, -doc["cents"])
    settled = [document() for _ in range(size * rng.randrange(6, 16))]  # paid, and both sides know
    books += [book(doc, paid=True) for doc in settled]

    balance = sum(doc["cents"] for doc in statement)
    open_total = sum(round(row["amount"] * 100) for row in books if row["status"] == "open")
    explained = sum(round(item["amount"] * 100) for item in found)
    assert balance - open_total == explained, case_id
    keys = ["".join(c for c in d["number"].lower() if c.isalnum()) for d in statement + settled]
    assert len(set(keys)) == len(keys), case_id

    # ---- render ----
    title, as_of, balance_label, credit_label, info = TITLES[lang]
    t = L[lang]
    rng.shuffle(statement)
    if rng.random() < .6:
        statement.sort(key=lambda doc: doc["date"])
    running, with_running = 0, rng.random() < .4
    lines = []
    for doc in statement:
        running += doc["cents"]
        kind = credit_label if doc["cents"] < 0 else t["inv"]
        line = (f"{doc['date'].strftime(numeric)}  {kind} {doc['number']}  "
                f"{money(doc['cents'], style)}")
        lines.append(line + (f"  | {money(running, style)}" if with_running else ""))
    parts = [
        f"{vendor['legal_name']} - {vendor['city']}\n{t['tid']} {vendor['tax_id']}",
        f"{title}\nAccount {account}\n{as_of} {day.strftime(numeric)} ({currency})",
        "\n".join(lines),
        f"{balance_label}: {currency} {money(balance, style)}",
    ]
    if rng.random() < .5:
        shown = rng.sample(settled, k=min(len(settled), 5))
        parts.append(info + ":\n" + "\n".join(
            f"{doc['number']}  {money(doc['cents'], style)}" for doc in shown))
    books.sort(key=lambda row: (row["date"], row["document"]))
    return {
        "id": case_id, "input": "\n\n".join(parts),
        "expected": {
            "account": account, "statement_date": day.isoformat(), "currency": currency,
            "statement_balance": balance / 100, "books_balance": open_total / 100,
            "discrepancies": sorted(found, key=lambda item: (item["document"], item["code"])),
        },
    }, books


def build() -> dict[str, list[dict]]:
    vendors = build_vendors(random.Random(5))
    files: dict[str, list[dict]] = {"books": []}
    account = 40000
    for split, (count, seed, size) in SPLITS.items():
        rng = random.Random(seed)
        files[f"cases-{split}"] = []
        for k in range(count):
            which = rng.randrange(len(VENDORS))
            account += rng.randrange(1, 20)
            case, books = make_case(rng, f"{split}-{k:03d}", vendors[which], VENDORS[which][4],
                                    str(account), size)
            files[f"cases-{split}"].append(case)
            files["books"] += books
    return files
