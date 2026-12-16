from app.services.offline import identify, identify_grid, spreadsheet_rows, read_printed, declaration_rows
from app.services.local_extract import LocalPage
from app.services.extract import ExtractedRow
from app.services.offline import located_rows
from app.services.source_layout import Word


def test_combined_trade_document():
    source = LocalPage("""PURCHASE CONTRACT
THE SELLER : | A TRADE CO., LTD
THE BUYER : | B TRADE LLC
Q'ty UnitPrice | Amount
No. | Description of Goods | PCS USD | USD
1 | Red Cup | 10 | 1.20 | 12.00
2 | Blue Cup | 11 | 1.10 | 12.10
TOTAL | 21 | 24.10""")
    out = read_printed(source, identify(source.text), {})
    assert [(p.role, p.name) for p in out.parties] == [
        ("SELLER", "A TRADE CO., LTD"), ("BUYER", "B TRADE LLC")]
    assert [(v.description.value, v.quantity.value, v.unit_price.value, v.amount.value)
            for v in out.line_items] == [("Red Cup","10","1.20","12.00"),("Blue Cup","11","1.10","12.10")]
    assert out.total_amount.value == "24.10"


def test_bilingual_notice():
    text = """THÔNG BÁO HÀNG ĐẾN
Tàu (Vessel) | : FIRST SHIP | Chuyến (Voy.) | : 0002N
Ngày đến (ETA) | : Aug 1, 2026 | Vận đơn phụ (H-B/L) | : X00123
Vận đơn chính (M-B/L) : 0000444
Container No. | Quantity | Description | Weight/Measurement
A PART OF 01X40'HC | 5 PLTS | GOODS | 2,345.600 KGS
ABCU0123456/40HC/SE0012 | 3.000 CBM
UNIT PRICE
FEE | 54.00 CBM"""
    labels = {}
    read_printed(LocalPage(text), identify(text), labels)
    assert labels["voyage"] == "0002N"
    assert labels["house_waybill_no"] == "X00123"
    assert labels["master_waybill_no"] == "0000444"
    assert labels["seal_no"] == "SE0012"
    assert labels["packages"] == "5"
    assert labels["gross_weight"] == "2,345.600"
    assert labels["volume"] == "3.000"


def test_unlabelled_carriage_and_ambiguous_scan():
    assert identify("FOR CHECK ONLY\nFREIGHT PREPAID\nABCU0123456 40'HQ FCL/FCL SEA0003") == "TRANSPORT_DOCUMENT"
    text = "00ZZ00001234"
    source = LocalPage(text, (Word(text, (.2, .2, .3, .3), .98),), scan=True)
    row = ExtractedRow("transport.waybill_no", text, text, None, 1, [.2, .2, .3, .3],
                       None, None, "IMAGE", True, "UNREVIEWED", True)
    found, = located_rows([row], source, "TRANSPORT_DOCUMENT")
    assert found.raw_value == text
    assert not found.grounding_verified and found.review_status == "NEEDS_REVIEW"


def test_renamed_customs_worksheet():
    rows = [[None]*16 for _ in range(45)]
    for n, label in ((4, "Số tờ khai"), (9, "Người nhập khẩu"), (21, "Người xuất khẩu"),
                     (30, "Số vận đơn"), (41, "Số hóa đơn"), (45, "Tổng trị giá hóa đơn")):
        rows[n-1][2] = label
    rows[40][9] = "A - 000689"
    grid = {"sheets": [{"name": "Tờ khai nhập", "rows": rows}]}
    assert identify_grid(grid) == "CUSTOMS_DECLARATION_SCAN"
    out = declaration_rows(None, [], grid, None)
    assert any(r.raw_value == "000689" and r.cell_ref == "Tờ khai nhập!J41" for r in out)


def test_separate_workbook_sections_and_units():
    grid = {"sheets": [{"name": "Trade", "rows":[
        ["COMMERCIAL INVOICE"],
        ["Description of goods", "Quantity/Unit", None, "Unit/Price", "Amount"],
        ["Cotton", "100", "KG", "1.00", "100.00"],
        ["TOTAL:", "100", "KG", None, "100.00"],
        ["PACKING LIST"],
        ["Description of goods", "Quantity", "Unit", "Gross weight"],
        ["Cotton", "100", "KG", "115"],
    ]}]}
    assert identify_grid(grid) == "COMMERCIAL_INVOICE"
    rows = spreadsheet_rows(grid, identify_grid(grid))
    assert [(r.raw_value,r.cell_ref) for r in rows if r.field_key=="line.unit"] == [
        ("KG","Trade!C3"), ("KG","Trade!C7")]
    assert [r.section_type for r in rows if r.field_key=="line.description"] == [
        "COMMERCIAL_INVOICE","PACKING_LIST"]
    assert len([r for r in rows if r.field_key=="line.amount"]) == 1


def test_rotated_export_and_weight_scope():
    from app.services.wood_layout import repair_wood_page
    lines = ["中华人民共和国海关出口货物报关单", "包装种类(92) 件数 毛重(千克) 净重(千克) 成交方式(1)",
             "木托 8 5000 4750 CFR", "集装箱标箱数及号码：2;ABCU0001234;"]
    words = tuple(Word(line, (0.1, y*.1, 0.9, y*.1+.02)) for y,line in enumerate(lines,1))
    rows = repair_wood_page([],words,1,"EXPORT_DECLARATION")
    values = {r.field_key: r.raw_value for r in rows}
    assert values["transport.packages"] == "8"
    assert values["transport.gross_weight_kg"] == "5000"
    assert values["transport.net_weight_kg"] == "4750"
    assert values["transport.container_no"] == "ABCU0001234"
    assert "transport.container_count" not in values


def test_insured_amount_is_not_invoice_total():
    source = LocalPage("""INSURANCE POLICY
Policy No:Z01234
被保险人(Insured)：A TRADE COMPANY LIMITED
N/M | 2 PALLETS | PAPER | USD 12,500.00""")
    labels = {}
    out = read_printed(source,identify(source.text),labels)
    assert labels["insured_amount"] == "12,500.00" and "total_amount" not in labels
    assert labels["doc_number"] == "Z01234"
    assert out.parties[0].role == "INSURED"
