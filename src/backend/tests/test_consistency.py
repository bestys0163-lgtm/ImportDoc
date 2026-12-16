from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import pymupdf

from app.models import Document, DocumentSection, ExtractedField, Shipment
from app.services.consistency import _locate_printed_volume_total, collect_sources, consistency_report, dismiss_finding, run_consistency_check
from app.services.consistency_groups import Evidence, Source, company, group_sources
from app.services.consistency_matrix import BILL, CONTRACT, DELIVERY, IMPORT, INVOICE, MANIFEST, NOTICE, ORIGIN, PACKING, public_matrix
from app.services.consistency_rules import MATCH, MISMATCH, MISSING, NOT_APPLICABLE, VERIFY, evaluate
from app.services.duplicates import detect_duplicates
from app.services.extract import ExtractionService
from app.services.fields import fields_for
from app.services.schemas import ExtractionOut
from app.services.source_layout import Word


def _source(doc_id, doc_type, fields, *, untrusted=(), lines=()):
    source = Source(doc_id, f"file-{doc_id}.pdf", doc_type, first_page=1)
    entries = [(key, value, None) for key, value in fields.items()]
    entries += [(key, value, index) for index, line in enumerate(lines) for key, value in line.items()]
    for index, (key, value, line) in enumerate(entries, 1):
        source.add(Evidence(doc_id * 100 + index, key, value, value, page=2,
                            grounded=key not in untrusted, line=line))
    return source


def _transport(waybill, container, **more):
    return {"transport.waybill_no": waybill, "transport.container_no": container, **more}


def _checks(sources, rule):
    return [result for result in evaluate(sources)[1] if result.rule == rule]


def test_focused_transport_checks_totals_not_each_container_weight():
    boxes = "XYZU0000202, ABCU0000101"
    notice = _source(1, NOTICE, _transport("OOLU12345678", boxes, **{
        "transport.gross_weight_kg": "45911", "transport.gross_weight_unit": "KG",
        "transport.arrival_date": "2026-06-09",
    }))
    bill = _source(2, BILL, _transport("OOLU12345678", boxes, **{
        "transport.gross_weight_kg": "45911", "transport.gross_weight_unit": "KGS",
    }), lines=[
        {"line.container_no": box, "line.gross_weight": mass, "line.gross_weight_unit": "KGS"}
        for box, mass in (("XYZU0000202", "23363"), ("ABCU0000101", "22548"))
    ])
    bill.add(Evidence(299, "transport.gross_weight_kg", "23363KGS", None, page=1, grounded=True))
    _, checks = evaluate([notice, bill], focused=True)
    result, = [check for check in checks if check.rule == "transport.gross_weight_kg"]
    assert result.status == MATCH
    assert result.comparison_values == {"1:0": "45911 kg", "2:0": "45911 kg"}
    assert all(e.id != 299 for e in result.evidence)
    assert not any(check.rule in {"transport.arrival_date", "line.identity", "line.gross_weight"} for check in checks)
    missing_port, = [check for check in checks if check.rule == "transport.discharge_port"]
    assert missing_port.status == MISSING and not missing_port.comparison_values


def test_focused_commercial_pairs_ignore_addresses_and_absent_optional_sources():
    contract = _source(1, CONTRACT, {"document.doc_number": "C-10", "party.buyer": "BUYER LTD",
                                    "party.buyer.address": "1 Harbour Rd", "totals.currency": "USD",
                                    "totals.total_amount": "480.00", "transport.invoice_terms": "CIF"})
    invoice = _source(2, INVOICE, {"reference.contract_no": "C-10", "party.buyer": "BUYER LTD",
                                  "party.buyer.address": "2 Harbour Rd", "totals.currency": "USD",
                                  "totals.total_amount": "480.00", "transport.invoice_terms": "CIF",
                                  "transport.payment_method": "T/T"})
    _, checks = evaluate([invoice, contract], focused=True)
    assert {check.rule for check in checks} == {"party.buyer", "totals.currency", "totals.total_amount", "transport.invoice_terms"}
    assert all(check.status == MATCH for check in checks)


def test_focused_notice_compares_port_of_discharge_and_checks_voyage_in_context():
    bill = _source(1, BILL, _transport("BL101010", "XYZU0000202", **{
        "transport.vessel": "M/V Morning Breeze", "transport.voyage": "004W",
        "transport.loading_port": "Norfolk, VA", "transport.discharge_port": "CAI MEP,VN", "transport.delivery_place": "Ho Chi Minh",
    }))
    notice = _source(2, NOTICE, _transport("BL101010", "XYZU0000202", **{
        "transport.vessel": "MORNING BREEZE", "transport.voyage": "005-W",
        "transport.loading_port": "Norfolk", "transport.discharge_port": "Cái Mép", "transport.delivery_place": "Cat Lai",
    }))
    groups, checks = evaluate([notice, bill], focused=True)
    assert len(groups) == 1
    assert {check.rule: check.status for check in checks if len(check.sources) == 2} == {
        "transport.waybill_no": MATCH, "transport.containers": MATCH, "transport.vessel": MATCH,
        "transport.voyage": VERIFY, "transport.loading_port": MATCH, "transport.discharge_port": MATCH,
    }
    assert next(check for check in checks if check.rule == "transport.discharge_port").comparison_values == {
        "1:0": "CAI MEP", "2:0": "CAI MEP",
    }


def test_focused_container_measurements_can_differ_even_when_total_matches():
    boxes = ("XYZU0000202", "ABCU0000101")
    common = _transport("BL101010", ", ".join(boxes), **{
        "transport.gross_weight_kg": "30000", "transport.gross_weight_unit": "KG",
    })
    def per_box(weights, unit, seals):
        return [{"line.container_no": box, "line.gross_weight": weight, "line.gross_weight_unit": unit,
                 "line.seal_no": seal} for box, weight, seal in zip(boxes, weights, seals)]

    packing = _source(1, PACKING, common, lines=per_box(("10", "20"), "MT", ("SEA001", "SEA002")))
    bill = _source(2, BILL, common, lines=per_box(("20000", "10000"), "KG", ("SEA002", "SEA001")))
    _, checks = evaluate([packing, bill], focused=True)
    assert next(check for check in checks if check.rule == "transport.gross_weight_kg").status == MATCH
    weights = {item.subject: item for item in checks if item.rule == "line.gross_weight"}
    assert {check.status for check in weights.values()} == {MISMATCH}
    assert weights["Container XYZU0000202"].comparison_values == {"1:0": "10000 kg", "2:0": "20000 kg"}
    assert sum(check.rule == "line.seal_no" and check.status == VERIFY for check in checks) == 2


def test_focused_rows_use_stable_order_reference_and_compare_units():
    invoice = _source(1, INVOICE, {"document.doc_number": "INV778899"}, lines=(
        {"line.order_no": "ORDER-01", "line.sku": "BLUE777", "line.description": "KD oak lumber",
         "line.quantity": "1", "line.unit": "MT"},
    ))
    packing = _source(2, PACKING, {"reference.invoice_no": "INV778899"}, lines=(
        {"line.order_no": "ORDER-01", "line.sku": "BLUE778", "line.description": "Kiln dried oak lumber",
         "line.quantity": "1000", "line.unit": "KG"},
    ))
    _, checks = evaluate([invoice, packing], focused=True)
    by_rule = {check.rule: check for check in checks}
    assert by_rule["line.description"].status == by_rule["line.quantity"].status == MATCH
    assert by_rule["line.sku"].status == MISMATCH
    assert by_rule["line.sku"].subject == "Đơn hàng ORDER-01"
    assert not {"line.unit", "line.identity"} & by_rule.keys()


def test_invoice_and_bundle_packing_compare_ports_and_containers_without_substituting_pod():
    invoice = _source(1, INVOICE, {"document.doc_number": "INV900", "transport.loading_port": "NORFOLK",
                                    "transport.destination_port": "CAT LAI, HCMC",
                                    "transport.container_no": "XYZU0000202, ABCU0000101"})
    packing = _source(2, PACKING, {"reference.invoice_no": "INV900", "transport.loading_port": "Norfolk",
                                     "transport.delivery_place": "HO CHI MINH CITY", "transport.route_to": "HOCHIMINH PORT",
                                     "transport.container_no": "ABCU0000101, XYZU0000202", "packing.bundle_order_no": "ORD900"})
    _, findings = evaluate([invoice, packing], focused=True)
    results = {item.rule: item for item in findings}
    assert results["transport.loading_port"].status == results["transport.containers"].status == MATCH
    assert results["transport.discharge_port"].status == MISSING
    assert results["transport.discharge_port"].comparison_values == {}
    assert {e.key for e in results["transport.discharge_port"].evidence} == {
        "transport.destination_port", "transport.delivery_place",
    }
    assert results["line.seal_no"].status == MISSING


def test_invoice_and_packing_match_seal_by_container_when_both_state_it():
    base = {"transport.discharge_port": "CAI MEP", "transport.container_no": "ABCU0000101, XYZU0000202"}
    rows = [{"line.container_no": "ABCU0000101", "line.seal_no": "SEAL111"},
            {"line.container_no": "XYZU0000202", "line.seal_no": "SEAL222"}]
    invoice = _source(1, INVOICE, {**base, "document.doc_number": "INV900"}, lines=rows)
    packing = _source(2, PACKING, {**base, "reference.invoice_no": "INV900"}, lines=rows[::-1])
    _, findings = evaluate([invoice, packing], focused=True)
    assert next(item for item in findings if item.rule == "transport.discharge_port").status == MATCH
    assert {(item.subject, item.status) for item in findings if item.rule == "line.seal_no"} == {
        ("Container ABCU0000101", MATCH), ("Container XYZU0000202", MATCH),
    }


def test_focused_manifest_only_compares_an_explicit_single_bill_scope():
    bill = _source(1, BILL, _transport("BL101010", "XYZU0000202"))
    manifest = _source(2, MANIFEST, _transport("BL101010, BL202020", "XYZU0000202, ABCU0000101"))
    _, checks = evaluate([bill, manifest], focused=True)
    assert not any(check.rule == "transport.waybill_no" for check in checks)
    one_bill = _source(3, MANIFEST, _transport("BL101010", "XYZU0000202"))
    _, checks = evaluate([bill, one_bill], focused=True)
    assert next(check for check in checks if check.rule == "transport.waybill_no").status == MATCH


def test_payment_codes_are_separate_from_documentary_conditions():
    contract = _source(1, CONTRACT, {"document.doc_number": "C-100", "transport.payment_method": "T/T"})
    invoice = _source(2, INVOICE, {
        "reference.contract_no": "C-100", "transport.payment_method": "T/T AGAINST COPY OF DOCUMENTS",
    }, untrusted=("transport.payment_method",))
    method, = _checks([contract, invoice], "transport.payment_method")
    condition, = _checks([contract, invoice], "payment.terms")
    assert method.status == MATCH
    assert method.comparison_values == {"1:0": "T/T", "2:0": "T/T"}
    assert method.evidence[1].raw == "T/T AGAINST COPY OF DOCUMENTS"
    assert condition.status == NOT_APPLICABLE and condition.severity == "INFO"
    assert condition.comparison_values == {"2:0": "AGAINST COPY OF DOCUMENTS"}


def test_different_payment_methods_and_conditions_still_need_review():
    contract = _source(1, CONTRACT, {
        "document.doc_number": "C-100", "transport.payment_method": "L/C AGAINST ORIGINAL DOCUMENTS",
    })
    invoice = _source(2, INVOICE, {
        "reference.contract_no": "C-100", "payment.terms": "T/T AGAINST COPIES OF THE DOCUMENTS",
    })
    method, = _checks([contract, invoice], "transport.payment_method")
    condition, = _checks([contract, invoice], "payment.terms")
    assert method.status == condition.status == VERIFY
    assert method.comparison_values == {"1:0": "L/C", "2:0": "T/T"}
    assert condition.comparison_values == {"1:0": "AGAINST ORIGINAL DOCUMENTS", "2:0": "AGAINST COPY OF DOCUMENTS"}


@pytest.mark.parametrize("address,expected", [
    ("KHANH BINH QUARTER, TAN HIEP WARD, HOCHIMINH CITY, VIETNAM", MATCH),
    ("KHANH BINH QUARTER, TAN HIEP WARD, HOCHIMINH CITY, 75413 VIETNAM", VERIFY),
    ("NORTH QUARTER, TAN HIEP WARD, HOCHIMINH CITY, VIETNAM", VERIFY),
])
def test_same_party_address_matches_typography_and_optional_postcode(address, expected):
    contract = _source(1, CONTRACT, {"document.doc_number": "C-100", "party.buyer": "BUYER LTD",
                                    "party.buyer.address": address})
    invoice = _source(2, INVOICE, {
        "reference.contract_no": "C-100", "party.buyer": "BUYER LTD",
        "party.buyer.address": "KHANH BINH QUARTER, TAN HIEP WARD HO CHI MINH CITY,75412 VIET NAM",
    }, untrusted=("party.buyer.address",))
    check, = _checks([contract, invoice], "party.buyer.address")
    assert check.status == expected


@pytest.mark.parametrize("invoice_boxes,invoice_volume,second_box,expected", [
    ("XYZU0000202, ABCU0000101", "86.678", "ABCU0000101", MATCH),
    ("XYZU0000202, ABCU0000101", None, "ABCU0000101", NOT_APPLICABLE),
    ("XYZU0000202", "44.108", "ABCU0000101", NOT_APPLICABLE),
    ("XYZU0000202", "86.678", "XYZU0000202", VERIFY),
])
def test_packing_volume_uses_disjoint_container_pages(invoice_boxes, invoice_volume, second_box, expected):
    invoice = _source(1, INVOICE, {"document.doc_number": "INV-100", "transport.container_no": invoice_boxes,
                                  "transport.volume_unit": "CBM"})
    if invoice_volume:
        invoice.add(Evidence(199, "transport.volume_cbm", invoice_volume, None, grounded=True, number_locale="period_decimal"))
    packing = _source(2, PACKING, {"reference.invoice_no": "INV-100"})
    for page, box, volume in ((3, "XYZU0000202", "44.108"), (4, second_box, "42.570")):
        for index, (key, value) in enumerate((
            ("packing.bundle_order_no", f"ORD-{page}"), ("transport.container_no", box),
            ("transport.volume_cbm", volume), ("transport.volume_unit", "CBM"),
        )):
            packing.add(Evidence(page * 100 + index, key, value, None, page=page, grounded=True, number_locale="period_decimal"))
    check, = _checks([invoice, packing], "transport.volume_cbm")
    assert check.status == expected
    if expected == MATCH:
        assert check.comparison_values == {"1:0": "86.678 m³", "2:0": "86.678 m³"}
        packed = {e.id for e in packing.evidence("transport.container_no")}
        assert {e.page for e in check.evidence if e.id in packed} == {3, 4}


def test_matches_the_printed_total_on_second_bill_page_instead_of_container_volume(monkeypatch):
    def word(text, x, y):
        return Word(text, (x, y, x + 0.035, y + 0.008), .96)

    pages = [
        (word("Measurement", .85, .2), word("44.108CBM", .85, .25), word("42.570CBM", .85, .4)),
        (word("Measurement", .85, .1), word("TOTAL:", .1, .11), word("86.678CBM", .85, .12)),
    ]
    monkeypatch.setattr("app.services.consistency.page_words", lambda path, page: pages[page])
    boxes = "XYZU0000202, ABCU0000101"
    notice = _source(1, NOTICE, _transport("OOLU12345678", boxes))
    notice.add(Evidence(111, "transport.volume_cbm", "86678 LTR", None, page=1, grounded=True))
    bill = _source(2, BILL, _transport("OOLU12345678", boxes))
    bill.add(Evidence(211, "transport.volume_cbm", "44.108CBM", None, page=1, number_locale="period_decimal"))
    bill.add(Evidence(212, "transport.volume_cbm", "86.678", None, page=2, number_locale="period_decimal"))
    _locate_printed_volume_total(bill, Path("bill.pdf"))
    check, = _checks([notice, bill], "transport.volume_cbm")
    assert check.status == MATCH
    assert check.comparison_values == {"1:0": "86.678 m³", "2:0": "86.678 m³"}
    assert [(e.id, e.page) for e in check.evidence if e.key == "transport.volume_cbm"] == [(111, 1), (212, 2)]
    assert bill.evidence("transport.volume_cbm")[0].bbox == list(pages[1][2].box)


@pytest.mark.parametrize("detail,repeat,boxes,expected", [
    ("42.57", "42.57", "XYZU0000202, ABCU0000101", MATCH),
    ("42.57", "43.57", "XYZU0000202, ABCU0000101", MISSING),
    (None, None, "XYZU0000202, ABCU0000101", MISSING),
    ("43.57", "43.57", "XYZU0000202, ABCU0000101", MISMATCH),
    ("42.57", "42.57", "XYZU0000202", NOT_APPLICABLE),
])
def test_sums_full_container_scope_once_across_repeated_delivery_pages(detail, repeat, boxes, expected):
    notice = _source(1, NOTICE, _transport("OOLU12345678", "XYZU0000202, ABCU0000101"))
    notice.add(Evidence(111, "transport.volume_cbm", "86.678CBM", None, grounded=True, number_locale="period_decimal"))
    delivery = _source(2, DELIVERY, _transport("OOLU12345678", boxes), lines=(
        {"line.container_no": "XYZU0000202", "line.volume": "44.108", "line.volume_unit": "CBM"},
        {"line.container_no": "ABCU0000101", "line.volume": detail, "line.volume_unit": "CBM"},
    ) if "," in boxes else ({"line.container_no": boxes, "line.volume": "44.108CBM"},))
    for index, row in list(delivery.lines.items()):
        for rows in row.values():
            for entry in rows:
                raw = repeat if index == 1 and entry.key == "line.volume" else entry.raw
                delivery.add(replace(entry, id=entry.id + 30, page=3, line=index + 2, raw=raw, normalized=raw,
                                     number_locale="period_decimal"))
        for entry in row.get("line.volume", []):
            row["line.volume"] = [replace(entry, number_locale="period_decimal")]
    check, = _checks([notice, delivery], "transport.volume_cbm")
    assert check.status == expected
    if expected == MATCH:
        assert check.comparison_values == {"1:0": "86.678 m³", "2:0": "86.678 m³"}
        assert [e.raw for e in check.evidence if e.key == "line.volume"] == ["44.108", "42.57"]


def test_cross_check_applies_reference_roles_and_checks_weights_units_and_net():
    bl = _source(1, BILL, _transport("BL00012345", "MSCU1234567", **{
        "transport.gross_weight_kg": "1200", "transport.gross_weight_unit": "KG",
        "transport.net_weight_kg": "1300", "transport.net_weight_unit": "KG",
        "transport.loading_port": "VNSGN", "transport.discharge_port": "USLAX",
        "transport.package_unit": "CTN", "transport.packages": "10",
        "document.issue_date": "2026-03-16",
    }))
    notice = _source(2, NOTICE, _transport("BL-00012345", "MSCU 1234567", **{
        "transport.gross_weight_kg": "1.2", "transport.gross_weight_unit": "MT",
        "transport.loading_port": "VNSGN", "transport.discharge_port": "USLAX",
        "transport.package_unit": "PLT", "transport.packages": "2",
        "document.issue_date": "2026-03-23",
    }))
    assert _checks([bl, notice], "transport.gross_weight_kg")[0].status == MATCH
    assert _checks([bl, notice], "transport.packages")[0].status == NOT_APPLICABLE
    assert _checks([bl, notice], "gross_net")[0].severity == "ERROR"
    assert not _checks([bl, notice], "document.issue_date")


@pytest.mark.parametrize("value,trusted,expected", [(None, False, MISSING), ("1500", False, VERIFY), ("1500", True, MISMATCH)])
def test_unreadable_unverified_and_verified_values_have_different_outcomes(value, trusted, expected):
    a = _source(1, BILL, {"transport.waybill_no": "BL00012345", "transport.gross_weight_kg": "1200", "transport.gross_weight_unit": "KG"})
    b = _source(2, NOTICE, {"transport.waybill_no": "BL00012345", "transport.gross_weight_kg": value, "transport.gross_weight_unit": "KG"},
                untrusted=() if trusted else ("transport.gross_weight_kg",))
    check, = _checks([a, b], "transport.gross_weight_kg")
    assert check.status == expected
    assert (check.severity == "ERROR") == (expected == MISMATCH)


def test_distinct_bills_and_boxes_without_other_evidence_remain_uncertain():
    a = _source(1, NOTICE, _transport("BL00012345", "MSCU1234567"))
    b = _source(2, NOTICE, _transport("BL00067890", "TLLU7654321"))
    groups, results = evaluate([a, b])
    assert len(groups) == 2
    assert [result.status for result in results] == [VERIFY]
    assert results[0].severity == "INFO"


def test_mixed_issuers_in_one_trade_bundle_link_by_buyer_printed_number_and_orders():
    contract = _source(1, CONTRACT, {
        "document.doc_number": "00111", "party.buyer": "RETURN GOLD INTERNATIONAL CO. LTD.",
        "party.seller": "SAMPLE TIMBER INTERNATIONAL LTD.",
    })
    invoice = _source(2, INVOICE, {
        "document.doc_number": "00111", "party.buyer": "RETURN GOLD INTERNATIONAL CO.,LTD(VN)",
        "document.issuer": "DEMO LUMBER CO., LTD", "transport.container_no": "XYZU0000202, ABCU0000101",
    }, lines=({"line.order_no": "5329-101"}, {"line.order_no": "5329-102"}), untrusted=("party.buyer", "document.doc_number"))
    packing = _source(3, PACKING, {
        "document.doc_number": "00111", "document.issuer": "SAMPLE TIMBER INT'L LTD",
        "packing.bundle_order_no": "5329-101", "transport.container_no": "XYZU0000202",
    })
    for index, document in enumerate((contract, invoice, packing), 1):
        document.document_id = 10
        document.section_id = index
        document.first_page = index
    groups, findings = evaluate([contract, invoice, packing])
    assert len(groups) == 1 and len(groups[0]["documents"]) == 3
    assert {(link["left"], link["right"]) for link in groups[0]["links"]} == {("10:1", "10:2"), ("10:2", "10:3")}
    assert not _checks([contract, invoice, packing], "bundle.document_link")
    assert not invoice.values("party.seller") and not packing.values("party.seller")
    assert {e.value for e in invoice.evidence("invoice.identity")} == {"00111"}
    assert {e.value for e in contract.evidence("contract.identity")} == {"00111"}
    assert not contract.values("invoice.identity")
    assert not any(check.rule == "document.issuer" for check in findings)


def test_commercial_roles_can_link_across_files_without_using_the_issuer():
    invoice = _source(1, INVOICE, {
        "party.buyer": "RETURN GOLD INTERNATIONAL CO LTD (VN)",
        "party.seller": "SAMPLE TIMBER INT'L LTD",
        "document.issuer": "INVOICING AGENT",
        "transport.container_no": "XYZU0000202",
    })
    declaration = _source(2, IMPORT, {
        "declaration.importer_name": "CÔNG TY TNHH QUỐC TẾ RETURN GOLD",
        "declaration.exporter_name": "SAMPLE TIMBER INTERNATIONAL LTD.",
        "document.issuer": "CUSTOMS AUTHORITY",
        "transport.container_no": "XYZU0000202",
    })
    assert company("CÔNG TY TNHH QUỐC TẾ RETURN GOLD") == company("RETURN GOLD INTERNATIONAL CO LTD (VN)")
    groups, links = group_sources([invoice, declaration])
    assert len(groups) == 1
    assert {"Cùng bên mua hoặc nhập khẩu", "Cùng bên bán hoặc xuất khẩu"} <= set(links[0].signals)


def test_repeated_parties_on_distinct_orders_do_not_merge_and_issuer_alone_is_not_a_link():
    parties = {"party.buyer": "BUYER LTD", "party.seller": "SELLER LTD", "document.issuer": "AGENT CO LTD",
               "document.issue_date": "2026-04-16", "transport.loading_port": "USLAX", "transport.discharge_port": "VNSGN"}
    invoice = _source(1, INVOICE, {**parties, "document.doc_number": "00111",
                      "transport.booking_no": "BOOK001", "transport.container_no": "XYZU0000202"},
                      lines=({"line.order_no": "ORDER-001"},))
    different_order = _source(2, PACKING, {**parties, "document.doc_number": "00111",
                                "transport.booking_no": "BOOK002", "transport.container_no": "ABCU0000101"},
                                lines=({"line.order_no": "ORDER-002"},))
    issuer_only = _source(3, PACKING, {"document.issuer": "AGENT CO LTD", "transport.container_no": "XYZU0000202"})
    groups, links = group_sources([invoice, different_order, issuer_only])
    assert len(groups) == 3 and not links


def test_multiple_bills_or_containers_in_one_invoice_group_do_not_create_mismatch():
    shared = {"reference.invoice_no": "INV455", "party.consignee": "BUYER CO LTD"}
    a = _source(1, NOTICE, _transport("BL00012345", "MSCU1234567", **shared))
    b = _source(2, NOTICE, _transport("BL00067890", "TLLU7654321", **shared))
    c = _source(3, PACKING, {**shared, "transport.container_no": "MSCU1234567, TLLU7654321"})
    groups, results = evaluate([a, b, c])
    assert len(groups) == 1
    assert all(result.status != MISMATCH for result in results)
    assert all(result.rule != "shipment.identity" for result in results)
    assert any("tập con" in result.reason for result in results)


def test_split_consignment_aggregates_only_disjoint_complete_container_lists():
    invoice = _source(1, INVOICE, {
        "document.doc_number": "INV455", "transport.container_no": "MSCU1234567, TLLU7654321",
        "transport.package_unit": "CARTONS", "transport.packages": "30",
        "transport.gross_weight_kg": "2", "transport.gross_weight_unit": "MT",
    })
    a = _source(2, PACKING, {
        "reference.invoice_no": "INV455", "transport.container_no": "MSCU1234567",
        "transport.package_unit": "CTN", "transport.packages": "10",
        "transport.gross_weight_kg": "500", "transport.gross_weight_unit": "KG",
    })
    b = _source(3, PACKING, {
        "reference.invoice_no": "INV455", "transport.container_no": "TLLU7654321",
        "transport.package_unit": "CTN", "transport.packages": "20",
        "transport.gross_weight_kg": "1600", "transport.gross_weight_unit": "KG",
    })
    assert not _checks([invoice, a], "partition.packages")
    assert _checks([invoice, a, b], "partition.packages")[0].status == MATCH
    mismatch, = _checks([invoice, a, b], "partition.gross_weight")
    assert mismatch.status == MISMATCH and mismatch.calculated_value == "2100"
    assert {source.document_id for source in mismatch.sources} == {1, 2, 3}


def test_distinct_commercial_and_route_evidence_prevents_cross_lot_comparison():
    groups_data = [
        ("INV100", "BL00012345", "MSCU1234567", "VNSGN", "USLAX", "CONTRACT55"),
        ("INV200", "BL00067890", "TLLU7654321", "CNSHA", "VNHPH", "CONTRACT55"),
    ]
    sources = []
    for i, (invoice, bill, container, loading, discharge, contract) in enumerate(groups_data):
        key = i * 3
        routes = {"transport.loading_port": loading, "transport.discharge_port": discharge}
        sources += [
            _source(key + 1, INVOICE, {"document.doc_number": invoice, "reference.contract_no": contract}),
            _source(key + 2, BILL, _transport(bill, container, **routes, **{"reference.invoice_no": invoice})),
            _source(key + 3, NOTICE, _transport(bill, container, **routes)),
        ]
    sources.append(_source(7, CONTRACT, {"document.doc_number": "CONTRACT55"}))
    groups, results = evaluate(sources)
    assert [len(g["documents"]) for g in groups] == [3, 3, 1]
    assert not any(r.group_id and {s.document_id for s in r.sources} & {1, 2, 3}
                   and {s.document_id for s in r.sources} & {4, 5, 6} for r in results)
    assert any(r.rule == "shipment.identity" and r.status == MATCH for r in results)


def test_shared_master_container_does_not_merge_distinct_house_and_invoice_scopes():
    data = {"transport.master_waybill_no": "MASTER345", "transport.waybill_no": "MASTER345",
            "transport.container_no": "MSCU1234567"}
    a = _source(1, BILL, {**data, "transport.house_waybill_no": "HOUSE100", "reference.invoice_no": "INV100"})
    b = _source(2, BILL, {**data, "transport.house_waybill_no": "HOUSE200", "reference.invoice_no": "INV200"})
    assert len(group_sources([a, b])[0]) == 2


def test_line_matching_follows_sku_not_row_position_and_compares_hs_origin_and_quantity():
    base = {"line.sku": "SKU-100", "line.description": "OAK WOOD PANEL", "line.unit": "PCS", "line.quantity": "10"}
    other = {"line.sku": "SKU-200", "line.description": "WOODEN CHAIR", "line.unit": "PCS", "line.quantity": "3"}
    invoice = _source(1, INVOICE, {"document.doc_number": "INV100"}, lines=[
        {**base, "line.hs_code": "4412.33.00", "line.origin_country_code": "VN"}, other,
    ])
    origin = _source(2, ORIGIN, {"reference.invoice_no": "INV100"}, lines=[
        other, {**base, "line.hs_code": "441233", "line.origin_country_code": "CN", "line.quantity": "11"},
    ])
    checks = evaluate([invoice, origin])[1]
    assert next(c for c in checks if c.rule == "line.hs_code").status == MATCH
    assert next(c for c in checks if c.rule == "line.origin_country_code").status == MISMATCH
    quantities = [c for c in checks if c.rule == "line.quantity"]
    assert {c.status for c in quantities} == {MATCH, MISMATCH}


def test_duplicate_skus_and_unrelated_descriptions_are_not_paired_by_row_number():
    a = _source(1, INVOICE, {"document.doc_number": "INV100"}, lines=[
        {"line.sku": "A100", "line.description": "OAK WOOD", "line.quantity": "10"},
        {"line.sku": "A100", "line.description": "OAK WOOD", "line.quantity": "20"},
    ])
    b = _source(2, PACKING, {"reference.invoice_no": "INV100"}, lines=[
        {"line.sku": "A100", "line.description": "OAK WOOD", "line.quantity": "30"},
    ])
    assert not _checks([a, b], "line.quantity")
    assert _checks([a, b], "line.identity")[0].status == VERIFY


def test_invoice_arithmetic_checks_quantity_price_base_discount_and_tax():
    invoice = _source(1, INVOICE, {
        "totals.currency": "USD", "totals.line_net_total": "22", "totals.allowance_amount": "2",
        "totals.charge_amount": "0", "totals.tax_exclusive_amount": "20",
        "totals.tax_amount": "2", "totals.tax_inclusive_amount": "24",
    }, lines=[
        {"line.quantity": "20", "line.unit_price": "120", "line.price_base_quantity": "100",
         "line.allowance_amount": "2", "line.charge_amount": "0", "line.amount": "22"},
    ])
    checks = {c.rule: c for c in evaluate([invoice])[1]}
    assert checks["invoice_line"].status == MATCH
    assert checks["invoice_subtotal"].status == MATCH
    assert checks["invoice_exclusive"].status == MATCH
    assert checks["invoice_inclusive"].status == MISMATCH
    assert checks["invoice_inclusive"].calculated_value == "22"


def test_unlisted_adjustments_make_price_arithmetic_a_check_for_review():
    invoice = _source(1, INVOICE, {"totals.currency": "USD"}, lines=[
        {"line.quantity": "20", "line.unit_price": "12", "line.amount": "22"},
    ])
    check, = _checks([invoice], "invoice_line")
    assert check.status == VERIFY
    assert check.calculated_value == "240"


def test_shipping_dates_and_seal_require_correct_context():
    a = _source(1, BILL, _transport("BL10000", "MSCU1234567", **{
        "transport.seal_no": "SEAL001", "transport.on_board_date": "2026-03-16",
        "transport.actual_arrival_date": "2026-03-14",
    }))
    b = _source(2, NOTICE, _transport("BL10000", "MSCU1234567", **{
        "transport.seal_no": "SEAL002", "transport.arrival_date": "2026-03-18",
    }))
    assert _checks([a, b], "transport_dates")[0].status == MISMATCH
    assert _checks([a, b], "transport.seal_no")[0].status == VERIFY
    assert _checks([a, b], "transport.arrival_date")[0].status == MISSING


def test_extraction_accepts_shipping_references_and_validates_ocr_boxes():
    result = ExtractionOut.model_validate({
        "loading_port": {"value": "VNSGN", "bbox": [0.1, 0.2, 0.3, 0.4]},
        "discharge_port": {"value": "USLAX", "bbox": [0.8, 0, 0.1, 1]},
        "invoice_ref_no": "INV455",
        "parties": [{"role": "notify", "name": {"value": "Notify Corp", "bbox": [0, 0, 1, 1]}}],
        "line_items": [{"sku": "SKU100", "hs_code": "441233"}],
    })
    assert result.loading_port.bbox == [0.1, 0.2, 0.3, 0.4]
    assert result.discharge_port.bbox is None
    assert result.invoice_ref_no.value == "INV455"
    assert result.parties[0].bbox == [0, 0, 1, 1]
    assert result.line_items[0].sku.value == "SKU100"
    assert len({r["field_key"] for r in public_matrix()}) == len(public_matrix())


def test_text_evidence_uses_the_page_that_contains_the_value_not_only_a_matching_quote(tmp_path):
    path = tmp_path / "two-pages.pdf"
    page_text = ["Cargo description", "Cargo description\nInvoice reference INV426"]
    with pymupdf.open() as pdf:
        for text in page_text:
            pdf.new_page().insert_text((40, 50), text)
        pdf.save(path)
    result = ExtractionOut.model_validate({
        "invoice_ref_no": {"value": "INV426", "source_quote": "Cargo description"},
        "loading_port": {"value": "NOTPRINTED", "source_quote": "Invoice reference INV426"},
    })
    rows = ExtractionService(None)._rows_from_result(
        fields_for(BILL), result, "TEXT_LAYER", page_text, None, path, BILL, text_indexes=[0, 1],
    )
    invoice = next(row for row in rows if row.field_key == "reference.invoice_no")
    port = next(row for row in rows if row.field_key == "transport.loading_port")
    assert invoice.page == 2 and invoice.bbox and invoice.grounding_verified
    assert port.page == 2 and not port.grounding_verified


async def _doc(session, shipment_id, doc_type, filename, **kwargs):
    doc = Document(shipment_id=shipment_id, filename=filename, file_ext=".pdf", storage_path=f"/tmp/{filename}",
                   checksum=filename, doc_type=doc_type, **{"status": "EXTRACTED", **kwargs})
    session.add(doc)
    await session.flush()
    return doc


async def _field(session, doc, key, value, **kwargs):
    field = ExtractedField(document_id=doc.id, field_key=key, raw_value=value, normalized_value=value,
                           **{"page": 2, "grounding_verified": True, **kwargs})
    session.add(field)
    await session.flush()
    return field


async def _seed(session):
    shipment = Shipment(code="LS1")
    session.add(shipment)
    await session.flush()
    pl = await _doc(session, shipment.id, PACKING, "packing-list.pdf")
    bill = await _doc(session, shipment.id, BILL, "bill.pdf")
    for doc in (pl, bill):
        await _field(session, doc, "transport.waybill_no", "BILL00001")
        await _field(session, doc, "transport.gross_weight_unit", "KG")
        await _field(session, doc, "transport.volume_cbm", "42.5")
        await _field(session, doc, "transport.volume_unit", "CBM")
    a = await _field(session, pl, "transport.gross_weight_kg", "26400", bbox=[0.1, 0.2, 0.3, 0.4])
    b = await _field(session, bill, "transport.gross_weight_kg", "26040")
    await session.commit()
    return SimpleNamespace(sid=shipment.id, pl=pl, bill=bill, a=a, b=b)


async def test_results_store_provenance_and_rerun_when_grounding_or_values_change(db_session):
    seed = await _seed(db_session)
    run = await run_consistency_check(db_session, None, seed.sid)
    report = await consistency_report(db_session, seed.sid)
    assert report["counts"]["error"] == 1
    assert {r["status"] for r in report["findings"]} >= {MATCH, MISMATCH}
    error = next(r for r in report["findings"] if r["status"] == MISMATCH)
    assert [s["filename"] for s in error["sources"]] == ["packing-list.pdf", "bill.pdf"]
    assert error["values"][0]["page"] == 2
    assert error["values"][0]["bbox"] == [0.1, 0.2, 0.3, 0.4]
    assert (await run_consistency_check(db_session, None, seed.sid)).id == run.id
    seed.b.grounding_verified = False
    await db_session.commit()
    assert (await consistency_report(db_session, seed.sid))["stale"]
    assert (await run_consistency_check(db_session, None, seed.sid)).id != run.id
    assert (await consistency_report(db_session, seed.sid))["counts"] == {"error": 0, "warning": 1}


async def test_dismissal_persists_after_identical_reextraction_but_reopens_on_changed_value(db_session):
    from app.models import ConsistencyFinding
    from sqlalchemy import select

    seed = await _seed(db_session)
    await run_consistency_check(db_session, None, seed.sid)
    finding = (await db_session.execute(select(ConsistencyFinding).where(ConsistencyFinding.severity == "ERROR"))).scalar_one()
    await dismiss_finding(db_session, finding, "đã đối chiếu")
    await db_session.delete(seed.a)
    await db_session.flush()
    a = await _field(db_session, seed.pl, "transport.gross_weight_kg", "26400")
    await db_session.commit()
    await run_consistency_check(db_session, None, seed.sid)
    report = await consistency_report(db_session, seed.sid)
    assert next(f for f in report["findings"] if f["severity"] == "ERROR")["dismissed"]
    a.raw_value = a.normalized_value = "27000"
    await db_session.commit()
    await run_consistency_check(db_session, None, seed.sid)
    assert (await consistency_report(db_session, seed.sid))["counts"]["error"] == 1


async def test_older_duplicate_marker_cannot_hide_distinct_container_scopes(db_session):
    seed = await _seed(db_session)
    a = await _doc(db_session, seed.sid, NOTICE, "notice-a.pdf")
    b = await _doc(db_session, seed.sid, NOTICE, "notice-b.pdf")
    for doc, container in ((a, "MSCU1234567"), (b, "TLLU7654321")):
        await _field(db_session, doc, "transport.waybill_no", "BILL00001")
        await _field(db_session, doc, "transport.container_no", container)
    await detect_duplicates(db_session, b)
    assert a.status == b.status == "EXTRACTED"
    a.duplicate_of_id, a.status = b.id, "IS_DUPLICATE_OF"
    await db_session.commit()
    sources = await collect_sources(db_session, seed.sid)
    assert {a.id, b.id} <= {source.document_id for source in sources}


async def test_bundle_uses_section_types_and_pages_without_mixing_their_fields(db_session):
    shipment = Shipment(code="BUNDLE")
    db_session.add(shipment)
    await db_session.flush()
    doc = await _doc(db_session, shipment.id, "OTHER", "bundle.pdf")
    invoice = DocumentSection(document_id=doc.id, section_type=INVOICE, page_start=0, page_end=0)
    origin = DocumentSection(document_id=doc.id, section_type=ORIGIN, page_start=1, page_end=1)
    db_session.add_all([invoice, origin])
    await db_session.flush()
    await _field(db_session, doc, "document.doc_number", "INV99", section_id=invoice.id, page=1)
    await _field(db_session, doc, "reference.invoice_no", "INV99", section_id=origin.id, page=2)
    await db_session.commit()
    await run_consistency_check(db_session, None, shipment.id)
    report = await consistency_report(db_session, shipment.id)
    finding = next(f for f in report["findings"] if f["field_key"] == "invoice.identity")
    assert finding["status"] == MATCH
    assert [v["page"] for v in finding["values"]] == [1, 2]
    assert {v["source_id"] for v in finding["values"]} == {f"{doc.id}:{invoice.id}", f"{doc.id}:{origin.id}"}
