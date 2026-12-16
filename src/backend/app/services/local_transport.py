"""Pair identifiers only in labelled container/seal columns of the same table."""
from __future__ import annotations

import re
from collections import defaultdict

from .local_rules import _NUMBER, _PACKAGE, _VOLUME, _WEIGHT
from .schemas import ExtractionOut, LineItemOut
from .source_layout import Word, visual_rows


_CONTAINER = re.compile(r"[A-Z]{4}\d{7}", re.I)
_SEAL = re.compile(r"(?=.*\d)[A-Z0-9-]{4,20}", re.I)
_UNIT = re.compile(r"KGS?|KGM|LBS?|TONS?|CBM|M[3³]|MT", re.I)


def _headings(row: list[Word]):
    for index, first in enumerate(row):
        label = first.text.upper().strip(" /:|.")
        last = first
        if label in {"CONTAINER", "CONT", "CNTR", "SEAL"} and index + 1 < len(row):
            last = row[index + 1]
            if last.box[0] - first.box[2] > .025:
                continue
            label += " " + last.text.upper().strip(" .:|")
        if re.fullmatch(r"(?:CONTAINER|CONT|CNTR|SEAL) *(?:NO|NUMBER|#)", label):
            yield label.startswith("SEAL"), (first.box[0], last.box[2])


def _in_column(word: Word, span: tuple[float, float]) -> bool:
    left, right = span
    return left - .012 <= word.x <= right + .015 and word.box[0] >= left - .025


def _seal(row: list[Word], span: tuple[float, float]) -> str | None:
    cells = [word for word in row if _in_column(word, span)]
    if len(cells) != 1:
        return None
    word = cells[0]
    if not _SEAL.fullmatch(word.text) or _CONTAINER.fullmatch(word.text):
        return None
    if re.fullmatch(r"\d+(?:KGS?|KGM|LBS?|TONS?|CBM|M[3³]|MT)", word.text, re.I):
        return None
    if any(0 <= other.box[0] - word.box[2] < .02 and _UNIT.fullmatch(other.text) for other in row):
        return None
    return word.text


def container_pairs(words: tuple[Word, ...]) -> list[tuple[str, str]]:
    rows = visual_rows(words)
    headers = [list(_headings(row)) for row in rows]
    pairs = []
    for index, labels in enumerate(headers):
        containers = [span for is_seal, span in labels if not is_seal]
        if len(containers) != 1:
            continue
        column = containers[0]
        seals = [(index, span) for is_seal, span in labels if is_seal]
        # On arrival notices the seal label and each seal occupy the next line.
        for below in range(index + 1, min(index + 3, len(rows))):
            if rows[below][0].y - rows[index][0].y <= .035:
                seals.extend((below, span) for is_seal, span in headers[below]
                             if is_seal and column[0] < sum(span) / 2 < column[1])
        if len(seals) != 1:
            continue
        end, seal_column = seals[0]
        stacked = end != index
        if not stacked and seal_column[0] < column[1]:
            continue
        previous_y = rows[end][0].y
        for position in range(end + 1, len(rows)):
            row = rows[position]
            if headers[position] or row[0].y - previous_y > .085:
                break
            matches = [word for word in row if _CONTAINER.fullmatch(word.text) and _in_column(word, column)]
            if len(matches) != 1:
                continue
            container = matches[0]
            previous_y = container.y
            if stacked:
                following = next((line for line in rows[position + 1:]
                                  if any(_in_column(word, column) for word in line)), None)
                if not following or following[0].y - container.y > .03:
                    continue
                seal = _seal(following, column)
            else:
                seal = _seal(row, seal_column)
            if seal:
                pairs.append((container.text, seal))

    by_container, by_seal = defaultdict(set), defaultdict(set)
    for container, seal in pairs:
        by_container[container.upper()].add(seal.upper())
        by_seal[seal.upper()].add(container.upper())
    return [(container, seal) for container, seal in dict.fromkeys(pairs)
            if len(by_container[container.upper()]) == len(by_seal[seal.upper()]) == 1]


def _arrival_rows(text: str, pairs: dict[str, str]) -> list[LineItemOut]:
    """Stacked notice rows print the package count and gross weight twice."""
    lines = [" ".join(line.replace("|", " ").split()) for line in text.splitlines()]
    pattern = re.compile(
        rf"[A-Z0-9]+ (?P<gross_weight>{_NUMBER}) (?P<package_count>\d+) "
        r"(?P<container_no>[A-Z]{4}\d{7}) (?:FCL|LCL) (?P=package_count) (?P=gross_weight) "
        rf"(?P<gross_weight_unit>{_WEIGHT}) (?P<description>.+)", re.I,
    )
    lower = re.compile(
        rf"({_WEIGHT}) (?P<package_unit>{_PACKAGE}) (?P<seal_no>[A-Z0-9-]+) "
        rf"(?P=package_unit) (?P<volume>{_NUMBER}) (?P<volume_unit>{_VOLUME})", re.I,
    )
    items = {}
    for line, following in zip(lines, lines[1:]):
        top = pattern.fullmatch(line)
        bottom = lower.fullmatch(following)
        if not top or not bottom or top["gross_weight_unit"] != bottom[1]:
            continue
        container = top["container_no"]
        if container in items or pairs.get(container) != bottom["seal_no"]:
            return []
        items[container] = LineItemOut.model_validate({**top.groupdict(), **bottom.groupdict()})
    return list(items.values()) if items.keys() == pairs.keys() else []


def apply_shipping_table(result: ExtractionOut, doc_type: str, text: str, pairs: dict[str, str]) -> None:
    """Bind seals by container ID only. Packaging, weight and volume are separate dimensions."""
    if pairs:
        result.container_no.value = ", ".join(pairs)
        result.seal_no.value = ", ".join(pairs.values())
        if doc_type == "ARRIVAL_NOTICE" and (items := _arrival_rows(text, pairs)):
            result.line_items = items
    for item in result.line_items:
        container = item.container_no.value
        if pairs:
            item.seal_no.value = pairs.get(container)
        elif item.seal_no.value and _CONTAINER.fullmatch(item.seal_no.value):
            item.seal_no.value = None
        if item.quantity.value and (item.quantity.value == item.package_count.value or
                                    not re.search(r"\b(?:QTY|QUANTITY|SỐ LƯỢNG)\b", text, re.I)):
            item.quantity.value = item.unit.value = None
        if item.package_unit.value and _UNIT.fullmatch(item.package_unit.value):
            item.package_unit.value = None
        # A number also printed in another column is not sufficient evidence
        # of a weight or volume if the document prints measurements inline.
        for field, unit in (("gross_weight", _WEIGHT), ("net_weight", _WEIGHT), ("volume", _VOLUME)):
            raw = getattr(item, field).value or ""
            if re.fullmatch(_NUMBER, raw) and re.search(rf"\d *{unit}\b", text, re.I):
                if not re.search(rf"(?<![\d.,]){re.escape(raw)} *{unit}\b", text, re.I):
                    getattr(item, field).value = None
                    getattr(item, field + "_unit").value = None
