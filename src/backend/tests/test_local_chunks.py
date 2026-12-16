import re

from app.services.extract import ExtractionService
from app.services.local_chunks import chunks
from app.services.local_extract import LocalPage


class TableReader:
    local = True

    def __init__(self):
        self.requests = []

    async def complete_json_validated(self, prompt, schema_name, schema, validator, **kwargs):
        text = prompt.split("Document data (| marks column gaps):\n")[-1]
        assert len(text) < 11000
        self.requests.append(text)
        items = [{"description": name, "quantity": qty, "unit": "PCS"}
                 for name, qty in re.findall(r"(PRODUCT-\d+)\s+(\d+)", text)]
        # This combines a real product with another row's quantity.
        if "PRODUCT-000" in text:
            items.append({"description": "PRODUCT-000", "quantity": "73"})
        return validator({"line_items": items})


async def test_large_grid_keeps_sparse_sheet_cells_and_distinct_lines(tmp_path):
    reader = TableReader()
    rows = [["Description", "Qty", "Unit"]]
    for n in range(56):
        rows.extend([[], [f"PRODUCT-{n:03}", 73 if n == 1 else 12, "PCS", "x" * 210]])
    grid = {"sheets": [{"name": "Invoice", "rows": rows},
                       {"name": "Annex", "rows": [[], ["PRODUCT-056", 12, "PCS"]]}]}
    fields = await ExtractionService(reader).extract(
        "COMMERCIAL_INVOICE", "a.xlsx", tmp_path / "a.xlsx", [], grid,
    )
    assert len(reader.requests) > 2
    assert "Description" in reader.requests[1]
    assert "Description" not in reader.requests[-1]
    products = [f for f in fields if f.field_key == "line.description"]
    assert [p.raw_value for p in products] == [f"PRODUCT-{n:03}" for n in range(57)]
    assert len({p.line_index for p in products}) == len({p.source_row_index for p in products}) == 57
    assert products[-2].cell_ref == "Invoice!A113"
    assert products[-1].cell_ref == "Annex!A2"
    quantities = [f for f in fields if f.field_key == "line.quantity"]
    assert len(quantities) == 57
    assert quantities[0].cell_ref == "Invoice!B3"
    assert quantities[1].cell_ref == "Invoice!B5"
    assert quantities[-1].cell_ref == "Annex!B2"


async def test_long_page_keeps_tail_evidence_and_page_number(tmp_path):
    reader = TableReader()
    page = "COMMERCIAL INVOICE\nPRODUCT-001 12 PCS\n" + "word " * 2500 + "\nPRODUCT-002 19 PCS"
    fields = await ExtractionService(reader).extract(
        "COMMERCIAL_INVOICE", "a.pdf", tmp_path / "a.pdf", [page], None,
    )
    assert len(reader.requests) >= 2
    products = [f for f in fields if f.field_key == "line.description"]
    assert [(p.raw_value, p.page) for p in products] == [("PRODUCT-001", 1), ("PRODUCT-002", 1)]
    assert len({p.line_index for p in products}) == 2


def test_unbroken_scan_text_is_bounded():
    source = LocalPage("文" * 24001, scan=True)
    parts = list(chunks(source, None))
    assert all(p.source.scan and len(p.source.text) < 11000 for p in parts)
    assert "".join(p.source.text for p in parts) == source.text
