"""Check commercial line items against printed, labelled columns."""
from __future__ import annotations

import re

from .normalize import infer_trade_locale, parse_trade_decimal
from .schemas import ExtractionOut, LineItemOut


_QTY = r"(?P<quantity>\d[\d.,]*)\s+(?P<unit>[A-Z]{1,6}[²³23]?)"
_MONEY = re.compile(rf"(?:\d+ )?{_QTY} (?P<unit_price>[\d.,]+) (?P<amount>[\d.,]+)", re.I)
_WEIGHT = re.compile(rf"(?P<package_count>\d+) {_QTY} (?P<gross_weight>[\d.,]+) (?P<net_weight>[\d.,]+)", re.I)


def apply_commercial_table(text: str, doc_type: str, result: ExtractionOut) -> None:
    """For a single printed row use its columns only if they reconcile with the total."""
    if doc_type not in {"SALES_CONTRACT_PO", "COMMERCIAL_INVOICE", "PACKING_LIST"}:
        return
    lines = [" ".join(line.replace("|", " ").split()) for line in text.splitlines()]
    packing = doc_type == "PACKING_LIST"
    pattern = _WEIGHT if packing else _MONEY
    heading = r"GW\s+NW\b" if packing else r"PRICE\s+AMOUNT\b"
    if not any(re.search(heading, line, re.I) for line in lines):
        return
    totals = [(i, line) for i, line in enumerate(lines) if re.match(r"^(?:\d+ )?TOTAL \d", line, re.I)]
    if len(totals) != 1:
        return
    end, total = totals[0]
    details = [(i, match) for i, line in enumerate(lines[:end]) if (match := pattern.fullmatch(line))]
    if len(details) != 1:
        return
    index, row = details[0]
    total_pattern = (r"(?P<package_count>\d+) TOTAL " + _QTY + r" (?P<gross_weight>[\d.,]+) (?P<net_weight>[\d.,]+)"
                     if packing else r"TOTAL " + _QTY + r" (?P<amount>[\d.,]+)")
    summary = re.fullmatch(total_pattern, total, re.I)
    if not summary or row["unit"].upper() != summary["unit"].upper():
        return
    locale = infer_trade_locale([*row.groups(), *summary.groups()])
    for key, value in summary.groupdict().items():
        if key != "unit":
            number = parse_trade_decimal(value, locale)
            if number is None or number != parse_trade_decimal(row[key], locale):
                return
    # A heading above the only printed detail is sometimes repeated as a second item.
    goods = [item for item in result.line_items if not (
        (item.description.value or "").upper() in {"PACKAGES", "DESCRIPTION", "DESCRIPTION OF GOODS", "TOTAL"}
        and not any(getattr(item, key).value for key in ("sku", "name", "spec", "hs_code"))
    )]
    if len(goods) > 1:
        return
    item = goods[0] if goods else LineItemOut()
    for key, value in row.groupdict().items():
        getattr(item, key).value = value
    if index and re.fullmatch(r"[^\d|:]{3,90}", lines[index - 1]) and "DESCRIPTION" not in lines[index - 1].upper():
        item.description.value = lines[index - 1]
    if index + 1 < end and re.search(r"\d\s*(?:MM|CM|GSM|MICRON)\b", lines[index + 1], re.I):
        item.spec.value = lines[index + 1]
    if packing:
        result.packages.value = summary["package_count"]
        result.gross_weight.value = summary["gross_weight"]
        result.net_weight.value = summary["net_weight"]
    else:
        result.total_amount.value = summary["amount"]
        currencies = {m[1] for line in lines[:index] if (m := re.fullmatch(r"\(([A-Z]{3})\) \(\1\)", line))}
        if len(currencies) == 1:
            result.currency.value = item.currency.value = currencies.pop()
    result.line_items = [item]
