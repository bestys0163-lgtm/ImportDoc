from pathlib import Path
from types import SimpleNamespace

from app.services.consistency_groups import Evidence, Source
from app.services.consistency_rules import evaluate
from app.services.extract import ExtractedRow, ExtractionService, apply_page_layout, order_extracted_rows
from app.services.fields import fields_for
from app.services.lumber_bundles import BundleCell
from app.services.page_router import STRATEGY_TEXT
from app.services.source_layout import Word


def test_bundle_columns_and_bottom_totals_are_not_amounts(monkeypatch):
    def word(text, x, y):
        return Word(text, (x - .015, y - .003, x + .015, y + .003))

    columns = [.10, .20, .30, .40, .50, .60, .70]
    words = [word(label, x, .20) for label, x in zip(
        ("Thickness", "Quality", "Item", "Bundle", "Length", "Pieces", "MBF"), columns,
    )]
    words += [word("ORDER", .103, .17), word("NUMBER", .15, .17), word("5329-101", .24, .17)]
    words += [word(label, x, .30) for label, x in zip(("4/4", "POPLAR", "1", "1131", "8", "288", "0.986"), columns)]
    words += [word("TOTAL", .1, .401), word("BUNDLES", .16, .40), word("1", .23, .40),
              word("288", .6, .40), word("0.986", .7, .40)]
    words += [word("2.327", .67, .43), word("CBM", .72, .43)]
    words += [word("CONTAINER", .10, .45), word("NO.:", .17, .45), word("XYZU0000202", .28, .45)]
    words += [word("PORT", .10, .49), word("OF", .15, .49), word("LOADING:", .20, .49), word("NORFOLK", .32, .49)]
    words += [word("PORT", .10, .52), word("OF", .15, .52), word("DELIVERY", .20, .52), word(":", .24, .52),
              word("HO", .29, .52), word("CHI", .34, .52), word("MINH", .39, .52), word("CITY", .44, .52)]
    words += [word("ORDER", .10, .54), word("NUMBER", .15, .54), word("5329-102", .24, .54)]
    words += [word("PORT", .10, .55), word("OF", .15, .55), word("DISCHARGE:", .20, .55), word("CAI MEP", .32, .55)]
    monkeypatch.setattr("app.services.extract.page_words", lambda *_args: tuple(words))

    incorrect_amount = ExtractedRow("line.amount", "0.986", "0.986", None, 3, None, None,
                                    None, "IMAGE", False, "NEEDS_REVIEW", True, line_index=5)
    wrong_port = ExtractedRow("transport.discharge_port", "HO CHI MINH CITY", None, None, 3, None, None,
                              None, "IMAGE", False, "NEEDS_REVIEW", False)
    repaired, recognized = apply_page_layout([incorrect_amount, wrong_port], Path("packing.pdf"), 2, "PACKING_LIST")
    assert recognized
    fields = {row.field_key: row for row in order_extracted_rows(repaired)}
    assert "line.amount" not in fields
    assert fields["line.bundle_no"].raw_value == "1131"
    assert fields["line.bundle_length"].raw_value == "8"
    assert (fields["line.bundle_pieces"].raw_value, fields["line.bundle_pieces"].unit) == ("288", "PCS")
    assert (fields["line.bundle_mbf"].normalized_value, fields["line.bundle_mbf"].unit) == ("0.986", "MBF")
    assert fields["transport.volume_cbm"].normalized_value == "2.327"
    assert list(fields).index("line.bundle_mbf") < list(fields).index("packing.total_mbf")
    assert fields["transport.loading_port"].raw_value == "NORFOLK"
    assert fields["transport.delivery_place"].raw_value == "HO CHI MINH CITY"
    assert fields["transport.delivery_place"].container_no == "XYZU0000202"
    assert fields["transport.delivery_place"].bbox[1] > fields["packing.total_bundles"].bbox[3]
    assert "transport.discharge_port" not in fields


def test_invoice_reads_printed_port_roles_without_discarding_goods(monkeypatch):
    def line(text, y):
        return tuple(Word(token, (.04 + i * .04, y, .06 + i * .04, y + .008)) for i, token in enumerate(text.split()))

    words = line("POL: NORFOLK PORT OF DESTINATION: CAT LAI", .75) + line("PORT OF DISCHARGE: CAI MEP", .79)
    monkeypatch.setattr("app.services.extract.page_words", lambda *_args: words)
    goods = ExtractedRow("line.description", "LUMBER", "LUMBER", None, 2, None, None,
                         None, "IMAGE", False, "UNREVIEWED", False, line_index=1)
    rows, bundle = apply_page_layout([goods], Path("invoice.pdf"), 1, "COMMERCIAL_INVOICE")
    assert not bundle and rows[0] is goods
    assert {row.field_key: row.raw_value for row in rows[1:]} == {
        "transport.loading_port": "NORFOLK", "transport.destination_port": "CAT LAI", "transport.discharge_port": "CAI MEP",
    }


async def test_recognized_bundle_reads_lines_locally_and_requests_only_metadata(monkeypatch):
    cell = BundleCell("line.bundle_no", "1131", [.1, .2, .3, .4], None, row=1)
    calls = []

    def read_layout(path, page):
        calls.append(page)
        return (), [cell]

    class Model:
        def extraction_model(self):
            return "test-model"

        async def complete_json_validated(self, prompt, name, schema, validate, **kwargs):
            assert 'để "line_items": []' in prompt
            return validate({"vessel": "TEST VESSEL", "line_items": [{"bundle_no": "other"}]})

    monkeypatch.setattr("app.services.extract._read_bundle_layout", read_layout)
    service = ExtractionService(Model())
    manifest = SimpleNamespace(strategy=STRATEGY_TEXT, text="TEST VESSEL", text_chars=11)
    rows = await service._extract_business_pages(
        fields_for("PACKING_LIST"), False, "packing.pdf", Path("packing.pdf"), "PACKING_LIST",
        [manifest.text], [manifest], [0],
    )
    assert calls == [0]
    assert {row.field_key: row.raw_value for row in rows} == {"transport.vessel": "TEST VESSEL", "line.bundle_no": "1131"}


def test_pack_mbf_is_compared_by_order_and_unit_in_a_confirmed_pdf():
    invoice = Source(1, "bundle.pdf", "COMMERCIAL_INVOICE", 11, first_page=2, same_lot_confirmed=True)
    packing = Source(1, "bundle.pdf", "PACKING_LIST", 12, first_page=3, same_lot_confirmed=True)
    invoice.add(Evidence(1, "transport.container_no", "XYZU0000202,ABCU0000101", None, page=2))
    invoice.add(Evidence(2, "line.order_no", "5329-101", None, page=2, line=1))
    invoice.add(Evidence(3, "line.quantity", "18.690", None, page=2, line=1, number_locale="period_decimal"))
    invoice.add(Evidence(4, "line.unit", "MBF", None, page=2, line=1))
    packing.add(Evidence(5, "transport.container_no", "XYZU0000202", None, page=3))
    packing.add(Evidence(6, "packing.bundle_order_no", "5329-101", None, page=3, grounded=True))
    packing.add(Evidence(7, "packing.total_mbf", "18.690", None, page=3, grounded=True, number_locale="period_decimal"))
    groups, checks = evaluate([invoice, packing])
    assert len(groups) == 1
    assert next(check for check in checks if check.rule == "packing.order_mbf").status == "MATCH"
    assert next(check for check in checks if check.rule == "transport.containers").status == "NOT_APPLICABLE"
