from dataclasses import replace

from app.services.source_layout import Word
from app.services.wood_commercial import commercial_cells


def _row(y, *cells):
    return tuple(Word(value, (x - .01, y - .004, x + .01, y + .004)) for x, value in cells)


def _invoice():
    return (
        _row(.10, (.12, "Bill"), (.18, "to"), (.64, "Date"), (.82, "Invoice"))
        + _row(.17, (.12, "VIET"), (.18, "NAM"), (.59, "April"), (.68, "16,2026"), (.82, "00045"))
        + _row(.260, (.617, "UNIT"), (.742, "TOTAL"))
        + _row(.268, (.085, "#"), (.106, "|"), (.138, "Order"), (.196, "Number"), (.302, "Product"),
               (.380, "Description"), (.512, "QUANTITY"), (.875, "Remark"))
        + _row(.277, (.617, "PRICE"), (.742, "AMOUNT"))
        + _row(.299, (.145, "A100-01"), (.264, "AYP"), (.288, "KD"), (.311, "4/4"), (.337, "#1"), (.381, "COMMON"))
        + _row(.315, (.081, "01"), (.493, "4.210"), (.542, "MBF"), (.633, "100.00"),
               (.670, "|"), (.695, "USD"), (.772, "421.00"))
        + _row(.342, (.144, "A100-02"), (.264, "AYP"), (.288, "KD"), (.311, "4/4"), (.337, "#1"), (.381, "COMMON"))
        + _row(.358, (.080, "02"), (.493, "2.035"), (.542, "MBF"), (.633, "100.00"),
               (.669, "}"), (.695, "USD"), (.771, "203.50"))
        + _row(.387, (.684, "INVOICE"), (.760, "AMOUNT"), (.796, ":"))
        + _row(.405, (.489, "6.245"), (.541, "MBF"), (.679, "USD"), (.768, "624.50"))
        + _row(.44, (.12, "CONTAINER"), (.18, "NO."))
    )


def test_invoice_keeps_order_identity_price_units_and_ocr_evidence():
    scan = tuple(replace(w, confidence=.83) for w in _invoice())
    cells = {(c.row, c.key): c for c in commercial_cells(scan, "COMMERCIAL_INVOICE")}
    assert cells[None, "document.doc_number"].text == "00045"
    assert cells[None, "document.issue_date"].text == "April 16,2026"
    assert cells[1, "line.order_no"].text == "A100-01"
    assert cells[2, "line.order_no"].text == "A100-02"
    assert cells[2, "line.description"].text == "AYP KD 4/4 #1 COMMON"
    assert cells[1, "line.quantity"].text == "4.210"
    assert cells[2, "line.quantity"].text == "2.035"
    assert cells[2, "line.quantity"].locale == "period_decimal"
    assert cells[2, "line.price_unit"].text == "MBF"
    assert cells[2, "line.unit_price"].text == "100.00"
    assert cells[2, "line.amount"].text == "203.50"
    assert cells[2, "line.amount"].confidence == .83
    assert cells[2, "line.amount"].box[1] > cells[1, "line.amount"].box[1]
    assert cells[None, "transport.goods_quantity"].text == "6.245"
    assert cells[None, "totals.total_amount"].text == "624.50"
    assert cells[None, "totals.currency"].text == "USD"
    assert (None, "transport.volume_cbm") not in cells


def test_invoice_ignores_wrong_form_unbalanced_rows_and_inconsistent_totals():
    assert not commercial_cells(_invoice(), "PACKING_LIST")
    for source, replacement in [("2.035", "2.305"), ("624.50", "999.99"), ("MBF", "M3"), ("Order", "Item")]:
        words = tuple(replace(w, text=replacement) if w.text == source else w for w in _invoice())
        assert not commercial_cells(words, "COMMERCIAL_INVOICE")


def test_contract_separates_volume_price_and_piece_count():
    words = (
        _row(.082, (.780, "No.:"), (.825, "00123"))
        + _row(.107, (.775, "Date"), (.798, ":"), (.844, "26-Feb-26"))
        + _row(.370, (.608, "Quantity"), (.736, "U'Price"), (.780, "/m3"), (.869, "Amount"))
        + _row(.392, (.565, "(PCS)"), (.650, "(M3)"), (.751, "(USD)"), (.869, "(USD)"))
        + _row(.445, (.276, "POPLAR"), (.363, "LUMBER,"), (.423, "KD"), (.662, "CIF"), (.710, "HCMC"))
        + _row(.469, (.572, "2,500"))
        + _row(.476, (.08, "1"), (.668, "10.02"), (.751, "500.00"), (.893, "5,010.00"))
        + _row(.535, (.335, "TOTAL"), (.572, "2,500"), (.668, "10.02"), (.893, "5,010.00"))
    )
    values = {(c.row, c.key): c.text for c in commercial_cells(words, "SALES_CONTRACT_PO")}
    assert values[None, "document.doc_number"] == "00123"
    assert values[None, "document.issue_date"] == "26-Feb-26"
    assert values[1, "line.description"] == "POPLAR LUMBER, KD"
    assert values[1, "line.quantity"] == "2,500"
    assert values[1, "line.unit"] == "PCS"
    assert values[1, "line.price_unit"] == "m3"
    assert values[1, "line.volume"] == "10.02"
    assert values[1, "line.unit_price"] == "500.00"
    assert values[None, "totals.total_amount"] == "5,010.00"
