from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from .port_labels import PORT_KEYS, read_labeled_ports
from .source_layout import Word, bounds, visual_rows


COLUMNS = ("THICKNESS", "QUALITY", "ITEM", "BUNDLE", "LENGTH", "PIECES", "MBF")
ORDER_NO = re.compile(r"[A-Z0-9]+(?:[-/][A-Z0-9]+)+|\d{4,}", re.I)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


@dataclass(frozen=True)
class BundleCell:
    key: str
    text: str
    box: list[float]
    confidence: float | None
    row: int | None = None
    unit: str | None = None
    locale: str | None = None

    @classmethod
    def from_words(cls, key: str, words: list[Word], row=None, unit=None, locale=None) -> BundleCell:
        confidence = min((word.confidence for word in words if word.confidence is not None), default=None)
        text = " ".join(word.text for word in words)
        if key in PORT_KEYS:
            text = re.sub(r"\s+,", ",", text)
        return cls(key, text, bounds(words), confidence, row, unit, locale)


def _token(word: Word) -> str:
    return word.text.strip(".:|").upper()


def read_lumber_bundles(
    words: tuple[Word, ...],
    read_cell: Callable[[tuple[float, float, float, float]], Word | None] | None = None,
) -> list[BundleCell]:
    """Read a bundle tally only after locating all seven printed column headings."""
    lines = visual_rows(words)
    for index, line in enumerate(lines):
        headings = {_token(word): word for word in line}
        if all(label in headings for label in COLUMNS):
            break
    else:
        return []
    axes = [headings[col].x for col in COLUMNS]
    if axes != sorted(set(axes)):
        return []
    boundaries = [(a + b) / 2 for a, b in zip(axes, axes[1:])]
    detail, merged = [], {"THICKNESS": [], "QUALITY": []}
    totals = None
    cells: list[BundleCell] = []

    def add(key, tokens, row=None, unit=None, locale=None):
        if tokens:
            cells.append(BundleCell.from_words(key, tokens, row, unit, locale))

    for row_index, line in enumerate(lines[index + 1:], start=index + 1):
        groups = {col: [] for col in COLUMNS}
        for word in line:
            groups[COLUMNS[sum(word.x > boundary for boundary in boundaries)]].append(word)
        tokens = [_token(w) for w in line]
        if tokens[:2] == ["TOTAL", "BUNDLES"]:
            totals = (row_index, line, groups)
            break
        for col in merged:
            merged[col].extend(w for w in groups[col] if _token(w))
        selected = {col: next((w for w in groups[col] if NUMBER.fullmatch(w.text)), None) for col in COLUMNS[2:]}
        if selected["BUNDLE"] and sum(value is not None for value in selected.values()) >= 3:
            detail.append(selected)

    if totals is None or not detail:
        return []
    total_index, line, groups = totals
    total_count = next((w for w in line[:5] if w.text.isdecimal()), None)
    if total_count is None or int(total_count.text) != len(detail):
        return []

    for line in reversed(lines[:index]):
        if [_token(w) for w in line[:2]] == ["ORDER", "NUMBER"]:
            order = next((w for w in line[2:] if ORDER_NO.fullmatch(w.text)), None)
            if order:
                add("packing.bundle_order_no", [order])
            break
    thickness = [w for w in merged["THICKNESS"] if re.fullmatch(r"\d+/\d+|\d{1,2}(?:[.,]\d+)?[\"']?", w.text)]
    if not thickness and read_cell and len(merged["THICKNESS"]) == 1:
        word = merged["THICKNESS"][0]
        guess = read_cell((word.box[0] - 0.009, word.box[1] - 0.003, word.box[2] + 0.009, word.box[3] + 0.003))
        if guess and re.fullmatch(r"\d+/\d+", guess.text) and (guess.confidence or 0) >= 0.6:
            thickness.append(guess)
    add("packing.bundle_thickness", thickness)
    add("packing.bundle_quality", merged["QUALITY"])

    # The header may be offset from the digits in scanned tables. Use the
    # centres of legible item numbers in the same column for tighter re-reads.
    positions = [r["ITEM"].x for n, r in enumerate(detail, 1)
                 if r["ITEM"] and r["ITEM"].text.lstrip("0") == str(n)]
    digit_axis = sum(positions) / len(positions) if len(positions) >= 2 else axes[2]
    for number, row in enumerate(detail, 1):
        center = row["BUNDLE"].y
        band = 0.0065
        if read_cell and (row["ITEM"] is None or row["ITEM"].text.lstrip("0") != str(number)):
            for axis, half, height in ((axes[2], .016, band), (digit_axis, .010, .006),
                                       (digit_axis, .012, .0075)):
                item = read_cell((axis-half, center-height, axis+half, center+height))
                if item and item.text.lstrip("0") == str(number) and (item.confidence or 0) >= .60:
                    row["ITEM"] = item
                    break
        if row["ITEM"] is not None and row["ITEM"].text.isdecimal() and int(row["ITEM"].text) == number:
            add("line.bundle_item", [row["ITEM"]], number)
        for col, key, unit in (("BUNDLE", "no", None), ("LENGTH", "length", None),
                               ("PIECES", "pieces", "PCS"), ("MBF", "mbf", "MBF")):
            word = row[col]
            if word is not None:
                if read_cell and word.confidence is not None and (word.confidence < 0.79 or (col == "MBF" and "," in word.text)):
                    precise = read_cell((word.x - 0.026, center - band, word.x + 0.026, center + band))
                    if precise and NUMBER.fullmatch(precise.text) and (precise.confidence or 0) > word.confidence:
                        word = precise
                locale = "period_decimal" if col == "MBF" and "," not in word.text else None
                add(f"line.bundle_{key}", [word], number, unit, locale)
    add("packing.total_bundles", [total_count], unit="BUNDLES")
    add("packing.total_pieces", [w for w in groups["PIECES"] if NUMBER.fullmatch(w.text)], unit="PCS", locale="period_decimal")
    add("packing.total_mbf", [w for w in groups["MBF"] if NUMBER.fullmatch(w.text)], unit="MBF", locale="period_decimal")

    total_y = total_count.y
    footer = []
    for line in lines[total_index + 1:]:
        if line[0].y > total_y + 0.16:
            break
        tokens = [_token(word) for word in line]
        if tokens[:2] in (["ORDER", "NUMBER"], ["TOTAL", "BUNDLES"]) or set(COLUMNS) <= set(tokens):
            break
        footer.append(line)
    for line in footer:
        if line[0].y > total_y + 0.06:
            continue
        for before, after in zip(line, line[1:]):
            if _token(after) == "CBM" and NUMBER.fullmatch(before.text):
                add("transport.volume_cbm", [before], unit="CBM", locale="period_decimal")
                add("transport.volume_unit", [after])
                break
        if len(line) > 1 and _token(line[0]) == "CONTAINER":
            match = next((w for w in line[1:] if re.fullmatch(r"[A-Z]{4}\d{7}", w.text)), None)
            if match:
                add("transport.container_no", [match])
    for key, value in read_labeled_ports(footer).items():
        add(key, value)
    return sorted(cells, key=lambda cell: (cell.box[1], cell.box[0]))
