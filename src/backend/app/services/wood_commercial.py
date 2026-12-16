"""Read timber orders measured in MBF and contracts priced per cubic metre."""
from __future__ import annotations

import re
from decimal import Decimal

from .commercial_table import read_contract_table
from .fields import fields_for
from .lumber_bundles import BundleCell, ORDER_NO
from .normalize import infer_trade_locale, normalize_currency, normalize_date, parse_trade_decimal
from .source_layout import Word, visual_rows


def _text(row):
    return " ".join(w.text for w in row).upper()


def _invoice_id(rows):
    # The billing address shares the baseline with the date and invoice number.
    labels = [invoice for row in rows for date, invoice in zip(row, row[1:])
              if date.text.upper().rstrip(":") == "DATE" and invoice.text.upper().rstrip(":") == "INVOICE"]
    if len(labels) != 1:
        return []
    label = labels[0]
    candidates = []
    for row in rows:
        if row[0].y <= label.y or abs(row[-1].x - label.x) > .09:
            continue
        if not re.fullmatch(r"(?=.*\d)[\w/-]+", row[-1].text):
            continue
        for size in range(1, min(4, len(row))):
            date = row[-size - 1:-1]
            if normalize_date(_text(date)):
                candidates.append([BundleCell.from_words("document.doc_number", [row[-1]]),
                                   BundleCell.from_words("document.issue_date", date)])
                break
    return candidates[0] if len(candidates) == 1 else []


def _invoice(rows):
    headings = [i for i, row in enumerate(rows) if "ORDER NUMBER PRODUCT DESCRIPTION QUANTITY" in _text(row)]
    if len(headings) != 1:
        return []
    header = headings[0]
    if header == 0 or "UNIT TOTAL" not in _text(rows[header - 1]):
        return []
    if header + 1 >= len(rows) or "PRICE AMOUNT" not in _text(rows[header + 1]):
        return []
    body = rows[header + 2:]
    ends = [i for i, row in enumerate(body) if _text(row) == "INVOICE AMOUNT"]
    if len(ends) != 1 or not ends[0] or ends[0] % 2 or ends[0] + 1 >= len(body):
        return []
    total = body[ends[0] + 1]
    if len(total) != 4 or total[1].text.upper() != "MBF" or not normalize_currency(total[2].text):
        return []
    locale = infer_trade_locale([total[0].text, total[3].text])
    if not locale:
        return []
    cells = []
    quantity_sum = amount_sum = Decimal(0)
    for i in range(0, ends[0], 2):
        order, values = body[i:i + 2]
        if len(order) < 2 or not ORDER_NO.fullmatch(order[0].text) or len(values) != 6:
            return []
        number, qty, unit, price, currency, amount = values
        if not number.text.isdecimal() or unit.text.upper() != "MBF" or currency.text != total[2].text:
            return []
        q, p, a = (parse_trade_decimal(w.text, locale) for w in (qty, price, amount))
        if None in (q, p, a) or abs(q * p - a) > Decimal("0.005"):
            return []
        quantity_sum += q
        amount_sum += a
        row = i // 2 + 1
        cells.extend([
            BundleCell.from_words("line.no", [number], row),
            BundleCell.from_words("line.order_no", order[:1], row),
            BundleCell.from_words("line.description", order[1:], row),
            BundleCell.from_words("line.quantity", [qty], row, unit.text, locale),
            BundleCell.from_words("line.unit", [unit], row),
            BundleCell.from_words("line.unit_price", [price], row, currency.text, locale),
            BundleCell.from_words("line.price_unit", [unit], row),
            BundleCell.from_words("line.amount", [amount], row, currency.text, locale),
            BundleCell.from_words("line.currency", [currency], row),
        ])
    if quantity_sum != parse_trade_decimal(total[0].text, locale) or amount_sum != parse_trade_decimal(total[3].text, locale):
        return []
    return _invoice_id(rows[:header]) + cells + [
        BundleCell.from_words("transport.goods_quantity", total[:1], unit=total[1].text, locale=locale),
        BundleCell.from_words("transport.goods_unit", total[1:2]),
        BundleCell.from_words("totals.currency", total[2:3]),
        BundleCell.from_words("totals.total_amount", total[3:], unit=total[2].text, locale=locale),
    ]


def _contract(words, rows):
    table = read_contract_table(words)
    if not table or len(table.lines) != 1:
        return []
    line = table.lines[0]
    for key, total in (("line.quantity", "transport.goods_quantity"), ("line.volume", "transport.volume_cbm"),
                       ("line.amount", "totals.total_amount")):
        if parse_trade_decimal(line[key].text, table.locale) != parse_trade_decimal(table.totals[total].text, table.locale):
            return []
    pieces = line["line.unit"]
    description = [[w for w in row if w.x < pieces.x] for row in rows
                   if pieces.y < row[0].y < line["line.amount"].y and re.search(r"\b(?:LUMBER|TIMBER)\b", _text(row))]
    if len(description) != 1 or not description[0]:
        return []
    cells = [BundleCell.from_words("line.description", description[0], 1)]
    for index, group in ((1, line), (None, table.totals)):
        for key, word in group.items():
            cells.append(BundleCell.from_words(key, [word], index, locale=table.locale))
    for row in rows:
        if row[0].y >= pieces.y:
            break
        if re.fullmatch(r"NO\.?:? [\w/-]*\d[\w/-]*", _text(row)):
            cells.append(BundleCell.from_words("document.doc_number", row[-1:]))
        if re.fullmatch(r"DATE:? \d{1,2}-[A-Z]{3}-(?:\d{2}|\d{4})", _text(row)):
            cells.append(BundleCell.from_words("document.issue_date", row[-1:]))
    return cells


def commercial_cells(words: tuple[Word, ...], doc_type: str) -> list[BundleCell]:
    if doc_type not in {"COMMERCIAL_INVOICE", "SALES_CONTRACT_PO"}:
        return []
    rows = visual_rows([w for w in words if w.text.strip("|{}: ")])
    cells = _invoice(rows) if doc_type == "COMMERCIAL_INVOICE" else _contract(words, rows)
    allowed = {spec.key for spec in fields_for(doc_type)}
    return [cell for cell in cells if cell.key in allowed]
