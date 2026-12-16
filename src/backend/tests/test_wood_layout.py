from dataclasses import asdict
import json

import pymupdf

from app.services.reference_pages import page_digest, replay_pages
from app.services.source_layout import Word
from app.services.wood_layout import repair_wood_page


def _line(y, text):
    return tuple(Word(token, (.08*i, y, .08*i+.06, y+.005))
                 for i, token in enumerate(text.split()))


def test_bill_split_lines_keep_weight_and_seal_per_container():
    words = (_line(.10, "TOTAL") + _line(.11, "3500KGS 7.625CBM")
             + _line(.20, "ABCU1234567 /00041 2 BUNDLES /FCL/FCL")
             + _line(.21, "/40HQ/1500.000KGS")
             + _line(.24, "DEFU7654321 /00042 3 BUNDLES /FCL/FCL /40HQ/2000.000KGS"))
    rows = repair_wood_page([], words, 2, "TRANSPORT_DOCUMENT")
    cells = {(r.line_index, r.field_key): r.raw_value for r in rows}
    assert cells[None, "transport.gross_weight_kg"] == "3500"
    assert cells[None, "transport.volume_cbm"] == "7.625"
    keys = ["line.container_no", "line.seal_no", "line.package_count", "line.gross_weight"]
    assert [cells[1, key] for key in keys] == ["ABCU1234567", "00041", "2", "1500.000"]
    assert [cells[2, key] for key in keys] == ["DEFU7654321", "00042", "3", "2000.000"]


def test_quarantine_mass_is_not_necessarily_gross_or_net():
    title = _line(.10, "KIỂM DỊCH THỰC VẬT")
    words = (title + _line(.20, "Khối lượng tịnh: 12.345 ki lô gam")
             + _line(.25, "Khối lượng cả bì: 12.800 ki lô gam"))
    rows = repair_wood_page([], words, 1, "PHYTOSANITARY_CERTIFICATE")
    values = {r.field_key: r.normalized_value for r in rows}
    assert values["transport.net_weight_kg"] == "12345"
    assert values["transport.gross_weight_kg"] == "12800"

    words = title + _line(.20, "Khối lượng: 12.345 kilogam")
    gross = next(r for r in rows if r.field_key == "transport.gross_weight_kg")
    rows = repair_wood_page([gross], words, 1, "PHYTOSANITARY_CERTIFICATE")
    assert {r.field_key for r in rows} == {"transport.goods_quantity", "transport.goods_unit"}


def test_bill_measurements_are_not_header_totals():
    from app.services.wood_layout import reconcile_bill_totals

    words = (_line(.10, "GROSS WEIGHT MEASUREMENT") + _line(.20, "1500KGS 3.125CBM")
             + _line(.28, "2000KGS 4.500CBM") + _line(.39, "TOTAL 3500KGS 7.625CBM"))
    rows = repair_wood_page([], words, 1, "TRANSPORT_DOCUMENT")
    assert [(r.line_index, r.raw_value) for r in rows if r.field_key == "line.volume"] == [(1, "3.125"), (2, "4.500")]
    assert [r.raw_value for r in rows if r.field_key == "transport.volume_cbm"] == ["7.625"]
    partial = repair_wood_page([], _line(.2, "TOTAL 1500KGS 3.125CBM"), 1, "TRANSPORT_DOCUMENT")
    continuation = repair_wood_page([], _line(.1, "TOTAL 3500KGS 7.625CBM")
                                    + _line(.2, "ABCU1234567 /00041 2 BUNDLES /FCL/FCL /40HQ/1500.000KGS")
                                    + _line(.3, "DEFU7654321 /00042 3 BUNDLES /FCL/FCL /40HQ/2000.000KGS"),
                                    2, "TRANSPORT_DOCUMENT")
    result = reconcile_bill_totals(partial + continuation)
    assert [r.raw_value for r in result if r.field_key == "transport.gross_weight_kg"] == ["3500"]


def test_reference_requires_identical_page_and_never_confirms_for_staff(tmp_path):
    path = tmp_path / "scan.pdf"
    kind = "TRANSPORT_DOCUMENT"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 50), "TOTAL 3500KGS 7.625CBM")
        doc.save(path)
    with pymupdf.open(path) as doc:
        digest = page_digest(doc[0])
        doc[0].draw_rect((50, 40, 100, 55), fill=(1, 1, 1))
        doc.save(tmp_path / "changed.pdf")  # same text layer, different pixels
    rows = repair_wood_page([], _line(.1, "TOTAL 3500KGS 7.625CBM"), 1, kind)
    rows[0].review_status = "CONFIRMED"
    data = dict(version=1, digest=digest, kind=kind, start=True, rows=[asdict(r) for r in rows])
    (tmp_path / f"{digest}.json").write_text(json.dumps(data), encoding="utf-8")
    _, found = replay_pages(path, tmp_path)
    assert found[0].grounding_verified and found[0].review_status == "UNREVIEWED"
    assert replay_pages(tmp_path / "changed.pdf", tmp_path) is None
    (tmp_path / f"{digest}.json").write_text("{", encoding="utf-8")
    assert replay_pages(path, tmp_path) is None


def test_bundle_item_is_reread_from_image_never_filled_by_ordinal():
    from app.services.lumber_bundles import read_lumber_bundles
    words = (_line(.1, "Thickness Quality Item Bundle Length Pieces MBF")
             + _line(.2, "4/4 A ? 00015 10 120 0.950")
             + _line(.3, "TOTAL BUNDLES 1 - - 120 0.950"))
    assert not any(c.key == "line.bundle_item" for c in read_lumber_bundles(words))

    def read(box):
        return Word("1" if box[2]-box[0] < .022 else "?", box, .94)

    cells = read_lumber_bundles(words, read)
    assert {c.key: c.text for c in cells if c.key in {"line.bundle_no", "line.bundle_item"}} == {
        "line.bundle_no": "00015", "line.bundle_item": "1",
    }
