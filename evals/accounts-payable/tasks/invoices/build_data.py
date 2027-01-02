"""Generate the invoices task: records, invoices, and their right answers.

Everything is synthetic and seeded, so it always gives the same data. Each
right answer is computed from the facts an invoice was rendered from, never
from a model's output and never from the rendered text.
"""

from __future__ import annotations

import calendar
import datetime as dt
import random

SPLITS = {"dev": (20, 11), "train": (40, 23), "test": (60, 37)}

# country: language, currency, tax rates, number style, numeric date format
COUNTRIES = {
    "IT": ("it", "EUR", (22, 10), "1.234,56", "%d/%m/%Y"),
    "DE": ("de", "EUR", (19, 7), "1.234,56", "%d.%m.%Y"),
    "FR": ("fr", "EUR", (20, 10), "1 234,56", "%d/%m/%Y"),
    "ES": ("es", "EUR", (21, 10), "1.234,56", "%d/%m/%Y"),
    "NL": ("nl", "EUR", (21, 9), "1.234,56", "%d-%m-%Y"),
    "GB": ("en", "GBP", (20, 5), "1,234.56", "%d/%m/%Y"),
    "US": ("en", "USD", (8, 4), "1,234.56", "%m/%d/%Y"),
    "CH": ("de", "CHF", (8, 3), "1'234.56", "%d.%m.%Y"),
}

# Look-alike names on purpose: the tax id is what tells two suppliers apart.
VENDORS = [
    ("Rossi Impianti S.r.l.", "Milano", "IT", (30, True), "FT 2026/{:04d}"),
    ("Rossi Impianti Elettrici S.r.l.", "Torino", "IT", (60, False), "2026-{:04d}/A"),
    ("Officine Bianchi S.p.A.", "Bologna", "IT", (60, True), "FATT-{:04d}-26"),
    ("Bianchi Officina Meccanica S.r.l.", "Modena", "IT", (30, False), "{:04d}/2026"),
    ("Müller Logistik GmbH", "Hamburg", "DE", (14, False), "RE-2026-{:04d}"),
    ("Mueller Logistics GmbH", "Bremen", "DE", (30, False), "RG{:04d}/26"),
    ("Nordwind Druck GmbH", "Kiel", "DE", (30, True), "2026/ND/{:04d}"),
    ("Papeterie Laurent SARL", "Lyon", "FR", (45, True), "FA26-{:04d}"),
    ("Laurent Papiers SAS", "Lille", "FR", (30, False), "F-2026-{:04d}"),
    ("Suministros García S.L.", "Valencia", "ES", (60, False), "FV/{:04d}/26"),
    ("García Suministros Industriales S.L.", "Zaragoza", "ES", (30, True), "A26/{:04d}"),
    ("Van Dijk Transport B.V.", "Rotterdam", "NL", (30, False), "VDT-{:04d}"),
    ("Van Dijk Techniek B.V.", "Utrecht", "NL", (14, True), "2026{:04d}"),
    ("Harper Office Supplies Ltd", "Leeds", "GB", (30, True), "INV-{:04d}-26"),
    ("Harper & Co Supplies Ltd", "Bristol", "GB", (30, False), "HC{:04d}"),
    ("Summit Data Services Inc.", "Denver", "US", (45, False), "SDS-26-{:04d}"),
    ("Summit Data Systems LLC", "Austin", "US", (30, False), "INV{:04d}-2026"),
    ("Alpen Werkzeug AG", "Zürich", "CH", (30, True), "AW-{:04d}/2026"),
]
TWIN = {0: 1, 1: 0, 2: 3, 3: 2, 4: 5, 5: 4, 6: 4, 7: 8, 8: 7, 9: 10, 10: 9, 11: 12, 12: 11,
        13: 14, 14: 13, 15: 16, 16: 15, 17: 6}

L = {
    "en": dict(inv="Invoice", no="Invoice no.", date="Invoice date", due="Payment due by",
               po="Your order", dn="Delivery note", net="Net total", tax="Tax {r}%",
               gross="Total including tax", dep="Deposit already received",
               pay="Balance to pay", bank="Bank account", tid="Tax ID", qty="Qty",
               term="Payable within {n} days of the invoice date.",
               disc="2% early-payment discount if paid within {n} days.",
               agreed="Payment terms: as agreed.",
               prev="Thank you for settling our previous invoice {no} over {amt} ({po}).",
               hello="Please find our invoice below.", service="Service period"),
    "it": dict(inv="Fattura", no="Fattura n.", date="Data fattura", due="Scadenza",
               po="Vostro ordine", dn="DDT", net="Totale imponibile", tax="IVA {r}%",
               gross="Totale fattura", dep="Acconto già versato", pay="Saldo da pagare",
               bank="IBAN", tid="Partita IVA", qty="Q.tà",
               term="Pagamento entro {n} giorni dalla data fattura.",
               disc="Sconto 2% per pagamento entro {n} giorni.",
               agreed="Pagamento: come da accordi.",
               prev="Grazie per il saldo della nostra precedente fattura {no} di {amt} ({po}).",
               hello="Vi trasmettiamo la nostra fattura.", service="Periodo di servizio"),
    "de": dict(inv="Rechnung", no="Rechnungsnr.", date="Rechnungsdatum", due="Zahlbar bis",
               po="Ihre Bestellung", dn="Lieferschein", net="Nettobetrag", tax="USt. {r}%",
               gross="Rechnungsbetrag brutto", dep="Bereits geleistete Anzahlung",
               pay="Noch zu zahlen", bank="IBAN", tid="USt-IdNr.", qty="Menge",
               term="Zahlbar innerhalb von {n} Tagen ab Rechnungsdatum.",
               disc="2% Skonto bei Zahlung innerhalb von {n} Tagen.",
               agreed="Zahlung wie vereinbart.",
               prev="Danke für den Ausgleich unserer letzten Rechnung {no} über {amt} ({po}).",
               hello="anbei erhalten Sie unsere Rechnung.", service="Leistungszeitraum"),
    "fr": dict(inv="Facture", no="Facture n°", date="Date de facture", due="Échéance",
               po="Votre commande", dn="Bon de livraison", net="Total HT", tax="TVA {r}%",
               gross="Total TTC", dep="Acompte déjà versé", pay="Reste à payer",
               bank="IBAN", tid="N° TVA", qty="Qté",
               term="Paiement à {n} jours à compter de la date de facture.",
               disc="Escompte de 2% pour paiement sous {n} jours.",
               agreed="Paiement selon nos accords.",
               prev="Merci pour le règlement de notre précédente facture {no} de {amt} ({po}).",
               hello="Veuillez trouver ci-dessous notre facture.", service="Période"),
    "es": dict(inv="Factura", no="Factura n.º", date="Fecha de factura", due="Vencimiento",
               po="Su pedido", dn="Albarán", net="Base imponible", tax="IVA {r}%",
               gross="Total factura", dep="Anticipo ya recibido", pay="Pendiente de pago",
               bank="IBAN", tid="NIF-IVA", qty="Cant.",
               term="Pago a {n} días desde la fecha de factura.",
               disc="2% de descuento por pago en {n} días.",
               agreed="Forma de pago: según lo acordado.",
               prev="Gracias por el pago de nuestra factura anterior {no} de {amt} ({po}).",
               hello="Adjuntamos nuestra factura.", service="Periodo de servicio"),
    "nl": dict(inv="Factuur", no="Factuurnr.", date="Factuurdatum", due="Te betalen voor",
               po="Uw bestelling", dn="Pakbon", net="Totaal excl. btw", tax="Btw {r}%",
               gross="Totaal incl. btw", dep="Reeds ontvangen aanbetaling",
               pay="Nog te betalen", bank="IBAN", tid="Btw-nr.", qty="Aantal",
               term="Te betalen binnen {n} dagen na factuurdatum.",
               disc="2% korting bij betaling binnen {n} dagen.",
               agreed="Betaling volgens afspraak.",
               prev="Dank voor de betaling van onze vorige factuur {no} van {amt} ({po}).",
               hello="Hierbij ontvangt u onze factuur.", service="Periode"),
}
MONTHS = {
    "en": "January February March April May June July August September October November December",
    "it": "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre "
          "dicembre",
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember",
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre "
          "diciembre",
    "nl": "januari februari maart april mei juni juli augustus september oktober november december",
}
ITEMS = ["A4-80", "KX-200", "LED-18", "PT-7", "SRV-01", "BOX-L", "CBL-5M", "TR-900"]


def money(cents: int, style: str) -> str:
    sign, cents = ("-" if cents < 0 else ""), abs(cents)
    whole, frac = f"{cents // 100:,}", f"{cents % 100:02d}"
    thousands, decimal = style[1], style[-3]
    return f"{sign}{whole.replace(',', thousands)}{decimal}{frac}"


def due_from_terms(day: dt.date, days: int, end_of_month: bool) -> dt.date:
    due = day + dt.timedelta(days=days)
    if end_of_month:
        due = due.replace(day=calendar.monthrange(due.year, due.month)[1])
    return due


def build_vendors(rng: random.Random) -> list[dict]:
    out = []
    for i, (name, city, country, (days, eom), _fmt) in enumerate(VENDORS):
        digits = "".join(rng.choice("0123456789") for _ in range(20))
        if country == "US":
            tax_id, bank = f"{digits[:2]}-{digits[2:9]}", f"{digits[:9]}-{digits[9:18]}"
        else:
            tax_id, bank = f"{country}{digits[:10]}", f"{country}{digits[10:12]}{digits[:18]}"
        out.append({
            "vendor_id": f"V-{101 + i * 7}", "legal_name": name, "city": city,
            "country": country, "tax_id": tax_id, "bank_account": bank,
            "currency": COUNTRIES[country][1],
            "payment_terms": {"days": days, "end_of_month": eom},
        })
    return out


class World:
    """The company's records. Shared by every split; each case adds its own rows."""

    def __init__(self) -> None:
        rng = random.Random(5)
        self.vendors = build_vendors(rng)
        self.orders: list[dict] = []
        self.ledger: list[dict] = []
        self.next_po = 41000
        self.next_no = [rng.randrange(110, 600) for _ in VENDORS]

    def po_number(self, rng: random.Random) -> str:
        self.next_po += rng.randrange(1, 9)
        return f"PO-{self.next_po}"

    def invoice_number(self, vendor: int, rng: random.Random) -> str:
        self.next_no[vendor] += rng.randrange(2, 9)
        return VENDORS[vendor][4].format(self.next_no[vendor])

    def past(self, vendor: int, number: str, day: dt.date, net: int) -> None:
        self.ledger.append({
            "vendor_id": self.vendors[vendor]["vendor_id"], "invoice_number": number,
            "invoice_date": day.isoformat(), "net_total": net / 100,
        })


def reformat(number: str, rng: random.Random) -> str:
    """The same invoice number as another clerk would have typed it."""
    return rng.choice([
        number.replace("-", " ").replace("/", " "), number.replace(" ", "").replace("/", "-"),
        number.lower().replace("-", ""),
    ])


def make_case(world: World, rng: random.Random, case_id: str) -> dict:
    vi = rng.randrange(len(VENDORS))
    vendor = world.vendors[vi]
    lang, currency, rates, style, numeric = COUNTRIES[vendor["country"]]
    day = dt.date(2026, 1, 12) + dt.timedelta(days=rng.randrange(300))
    previous = world.invoice_number(vi, rng)
    number = world.invoice_number(vi, rng)

    # What is wrong with it, if anything.
    odds = {"DUPLICATE": .18, "BANK_MISMATCH": .18, "TOTALS_MISMATCH": .12, "PO_INVALID": .16}
    wrong = {code for code, p in odds.items() if rng.random() < p}
    if "PO_INVALID" not in wrong:
        wrong |= {c for c, p in {"PO_CLOSED": .13, "CURRENCY_MISMATCH": .1}.items()
                  if rng.random() < p}
        if "CURRENCY_MISMATCH" not in wrong and rng.random() < .28:
            wrong.add("OVER_PO")

    # Amounts, in cents.
    lines = [(rng.choice(ITEMS), rng.randrange(1, 30), rng.randrange(450, 48000))
             for _ in range(rng.randrange(1, 5))]
    split = len(lines) > 1 and rng.random() < .4
    line_rates = [rates[1] if split and k == 0 else rates[0] for k in range(len(lines))]
    reverse_charge = not split and vendor["country"] not in ("IT", "US") and rng.random() < .12
    if reverse_charge:
        line_rates = [0] * len(lines)
    base: dict[int, int] = {}
    for (_, qty, price), rate in zip(lines, line_rates, strict=True):
        base[rate] = base.get(rate, 0) + qty * price
    taxes = {rate: (amount * rate + 50) // 100 for rate, amount in base.items()}
    net, tax = sum(base.values()), sum(taxes.values())
    gross = net + tax
    if "TOTALS_MISMATCH" in wrong:
        gross += rng.choice([-9000, 9000, 900, 1000, -1000, 90, 10000])
    deposit = rng.randrange(5, 40) * net // 100 if rng.random() < .3 else 0

    # The purchase order.
    po_printed: str | None = world.po_number(rng)
    po_vendor, exists = vi, True
    if "PO_INVALID" in wrong:
        kind = rng.choice(["absent", "unknown", "other_vendor"])
        if kind == "absent":
            po_printed, exists = None, False
        elif kind == "unknown":
            exists = False
        else:
            po_vendor = TWIN[vi]
    if exists:
        total = net * rng.randrange(115, 400) // 100
        if "OVER_PO" in wrong:
            excess = total * rng.randrange(26, 110) // 1000
        elif rng.random() < .3:  # over the order, but inside the 2% tolerance
            excess = total * rng.randrange(4, 18) // 1000
        else:
            excess = -(total * rng.randrange(3, 30) // 100)
        already = max(0, total + excess - net)
        if "OVER_PO" in wrong and (already + net) * 100 <= total * 102:
            wrong.discard("OVER_PO")
        world.orders.append({
            "po_number": po_printed, "vendor_id": world.vendors[po_vendor]["vendor_id"],
            "status": "closed" if "PO_CLOSED" in wrong else "open",
            "currency": ("USD" if currency != "USD" else "EUR")
            if "CURRENCY_MISMATCH" in wrong else currency,
            "total_net": total / 100, "already_invoiced_net": already / 100,
        })

    # Past invoices: a duplicate, a near miss, or the same number from someone else.
    if "DUPLICATE" in wrong:
        world.past(vi, reformat(number, rng), day - dt.timedelta(days=rng.randrange(3, 30)), net)
    elif rng.random() < .3:
        world.past(TWIN[vi], number, day - dt.timedelta(days=rng.randrange(3, 60)), net)
    previous_net = rng.randrange(20000, 900000)
    previous_po = world.po_number(rng)
    world.past(vi, previous, day - dt.timedelta(days=rng.randrange(25, 90)), previous_net)

    bank = vendor["bank_account"]
    if "BANK_MISMATCH" in wrong:
        at = rng.randrange(6, len(bank) - 2)
        old = bank[at] if bank[at].isdigit() else "0"
        bank = bank[:at] + str((int(old) + rng.randrange(1, 9)) % 10) + bank[at + 1:]
        if bank == vendor["bank_account"]:  # pragma: no cover - the edit always changes a digit
            raise AssertionError("bank account did not change")

    # When it is due: printed, a term on the invoice, or the vendor's own terms.
    due_kind = rng.choices(["date", "term", "vendor"], [.3, .3, .4])[0]
    term_days = rng.choice([7, 10, 15, 20, 45])
    if due_kind == "date":
        due = day + dt.timedelta(days=rng.randrange(8, 75))
    elif due_kind == "term":
        due = day + dt.timedelta(days=term_days)
    else:
        terms = vendor["payment_terms"]
        due = due_from_terms(day, terms["days"], terms["end_of_month"])

    # ---- render ----
    t = L[lang]
    long_dates = rng.random() < .35

    def show(d: dt.date) -> str:
        if not long_dates:
            return d.strftime(numeric)
        month = MONTHS[lang].split()[d.month - 1]
        if vendor["country"] == "US":
            return f"{month} {d.day}, {d.year}"
        return f"{d.day}{'.' if lang == 'de' else ''} {month} {d.year}"

    def amt(cents: int) -> str:
        shown = money(cents, style)
        return f"{currency} {shown}" if rng.random() < .5 else f"{shown} {currency}"

    grouped = bank if vendor["country"] == "US" else " ".join(
        bank[k:k + 4] for k in range(0, len(bank), 4))
    head = [f"{vendor['legal_name']} - {vendor['city']}", f"{t['tid']} {vendor['tax_id']}"]
    ids = [f"{t['no']} {number}", f"{t['date']}: {show(day)}"]
    if po_printed:
        ids.append(f"{t['po']}: {po_printed}")
    if rng.random() < .5:
        ids.append(f"{t['dn']}: {rng.randrange(100000, 999999)}")
    if rng.random() < .3:
        start = day - dt.timedelta(days=30)
        ids.append(f"{t['service']}: {show(start)} - {show(day - dt.timedelta(days=1))}")
    body = [f"{item}  {t['qty']} {qty} x {money(price, style)} = {money(qty * price, style)}"
            f"  ({rate}%)"
            for (item, qty, price), rate in zip(lines, line_rates, strict=True)]
    totals = [f"{t['net']}: {amt(net)}"]
    totals += [f"{t['tax'].format(r=rate)}: {amt(taxes[rate])}" for rate in sorted(taxes)]
    if reverse_charge:
        totals.append("Reverse charge / VAT 0%")
    totals.append(f"{t['gross']}: {amt(gross)}")
    if deposit:
        totals += [f"{t['dep']}: {amt(-deposit)}", f"{t['pay']}: {amt(gross - deposit)}"]
    pay = []
    if due_kind == "date":
        pay.append(f"{t['due']}: {show(due)}")
    elif due_kind == "term":
        pay.append(t["term"].format(n=term_days))
    elif rng.random() < .5:
        pay.append(t["agreed"])
    if rng.random() < .3:
        pay.append(t["disc"].format(n=5))
    pay.append(f"{t['bank']}: {grouped}")
    note = []
    if rng.random() < .4:
        note = [t["prev"].format(no=previous, amt=amt(previous_net), po=previous_po)]

    if rng.random() < .35:  # forwarded e-mail
        blocks = [["From: accounts@supplier.example", f"Subject: {t['inv']} {number}"],
                  [t["hello"], *note], ids, body, totals, pay, head]
    else:
        rng.shuffle(ids)
        blocks = [head, [t["inv"].upper()], ids, body, totals, pay, note]
    text = "\n\n".join("\n".join(b) for b in blocks if b)

    reasons = sorted(wrong)
    return {
        "id": case_id, "input": text,
        "expected": {
            "vendor_id": vendor["vendor_id"], "invoice_number": number,
            "invoice_date": day.isoformat(), "due_date": due.isoformat(), "currency": currency,
            "net_total": net / 100, "vat_total": tax / 100, "gross_total": gross / 100,
            "po_number": po_printed, "decision": "hold" if reasons else "approve",
            "hold_reasons": reasons,
        },
    }


def build() -> dict[str, list[dict]]:
    world = World()
    cases = {}
    for split, (count, seed) in SPLITS.items():
        rng = random.Random(seed)
        cases[split] = [make_case(world, rng, f"{split}-{k:03d}") for k in range(count)]
    random.Random(1).shuffle(world.orders)
    world.ledger.sort(key=lambda row: (row["vendor_id"], row["invoice_date"]))
    return {"vendors": world.vendors, "purchase_orders": world.orders, "ledger": world.ledger,
            **{f"cases-{split}": rows for split, rows in cases.items()}}
