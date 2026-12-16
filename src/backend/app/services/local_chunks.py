"""Bound local requests while retaining the original page or spreadsheet coordinates."""
from __future__ import annotations

import re
from dataclasses import dataclass

from openpyxl.utils.cell import coordinate_from_string

from .excel_reader import exact_cell_locations
from .local_extract import LocalPage
from .source_layout import visual_rows

# Leave space for the schema, the previous column headings and JSON output.
_MAX_TEXT = 8000
_MAX_ROWS = 24
_COLUMNS = re.compile(
    r"\b(?:description|sku|quantity|qty|unit price|amount|hs code|mô tả|số lượng|đơn giá|thành tiền)\b",
    re.I,
)


@dataclass
class LocalChunk:
    source: LocalPage
    grid: dict | None
    sheet_rows: tuple[int, ...] = ()

    def original_cell(self, ref: str) -> str:
        sheet, cell = ref.rsplit("!", 1)
        col, row = coordinate_from_string(cell)
        return f"{sheet}!{col}{self.sheet_rows[row - 1]}"


def _parts(text):
    """Only break a physical row if that row alone exceeds the budget."""
    while len(text) > _MAX_TEXT:
        end = text.rfind(" ", 0, _MAX_TEXT)
        if end <= 0:
            end = _MAX_TEXT
        yield text[:end]
        text = text[end:].lstrip()
    if text:
        yield text


def _batches(lines):
    batch, size, columns = [], 0, ""
    for index, line in lines:
        for part in _parts(line):
            if batch and (size + len(part) > _MAX_TEXT or len(batch) >= _MAX_ROWS):
                yield columns, batch
                # Carry only column headings, never the preceding data row.
                for _, text in batch:
                    if len(text) < 350 and not re.search(r"\d", text) and len(_COLUMNS.findall(text)) >= 2:
                        columns = text + "\n"
                    if re.match(r"^(?:grand )?total\b|^tổng\b", text, re.I):
                        columns = ""
                batch, size = [], 0
            batch.append((index, part))
            size += len(part) + 1
    if batch:
        yield columns, batch


def chunks(source: LocalPage, grid: dict | None):
    if grid is not None:
        for sheet in grid["sheets"]:
            lines = ((i, "  ".join(str(v) for v in row if v is not None))
                     for i, row in enumerate(sheet["rows"], 1))
            for columns, batch in _batches(lines):
                indices = tuple(i for i, _ in batch)
                rows = [sheet["rows"][i - 1] for i in indices]
                text = columns + "\n".join(line for _, line in batch)
                yield LocalChunk(LocalPage(text), {"sheets": [{"name": sheet["name"], "rows": rows}]}, indices)
        return

    lines = source.text.split("\n")
    layout = visual_rows(source.words)
    for columns, batch in _batches(enumerate(lines)):
        text = columns + "\n".join(line for _, line in batch)
        words = ()
        if len(layout) == len(lines):
            words = tuple(word for i, line in batch if line == lines[i] for word in layout[i])
        yield LocalChunk(LocalPage(text, words, source.scan), None)


def locate_items(items, grid, detail):
    """Disambiguate repeated quantities/units using the rest of the same physical row."""
    locations = exact_cell_locations(grid)

    def row_number(ref):
        return coordinate_from_string(ref.rsplit("!", 1)[1])[1]

    for item in items:
        candidates = []
        for key in detail:
            field = getattr(item, key)
            if not field.value:
                continue
            refs = locations.get(" ".join(field.value.casefold().split()), [])
            if refs:
                candidates.append((field, refs))
        if not candidates:
            continue
        possible = set.intersection(*({row_number(ref) for ref in refs} for _, refs in candidates))
        if len(possible) != 1:
            # Evidence split across unrelated rows cannot establish one goods line.
            continue
        row = possible.pop()
        for field, refs in candidates:
            matches = [ref for ref in refs if row_number(ref) == row]
            if len(matches) == 1:
                field.cell_ref = matches[0]
        yield item
