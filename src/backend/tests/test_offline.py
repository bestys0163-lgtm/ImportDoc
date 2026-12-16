from app.services.offline import identify, identify_grid, spreadsheet_rows, read_printed, declaration_rows
from app.services.local_extract import LocalPage
from app.services.extract import ExtractedRow
from app.services.offline import located_rows
from app.services.source_layout import Word
from app.services.wood_layout import repair_wood_page


def test_bill_classification_ignores_a_service_contract_reference():
    text = """PORT TO PORT OR COMBINED TRANSPORT BILL OF LADING
1. Shipper Insert Name Address and Phone/Fax | Booking No. | Bill of Lading No.
TEST LLC | 00654321 | ABCD00654321
SERVICE CONTRACT NUMBER SC12005
2. Consignee Insert Name Address and Phone/Fax"""
    assert identify(text) == "TRANSPORT_DOCUMENT"
    assert identify("SERVICE CONTRACT\nNo.: 0517\nTerms of service") == "SERVICE_CONTRACT"


def test_supervision_seal_is_attached_to_the_printed_container():
    words = _printed_lines("DANH SÁCH CONTAINER", "ĐỦ ĐIỀU KIỆN QUA KHU VỰC GIÁM SÁT HẢI QUAN",
                           "4. Số tờ khai: 000000012345", "Page 1", "XÁC NHẬN", "SỐ SEAL",
                           "SỐ HIỆU", "HẢI QUAN", "(1)", "(2)", "(3)", "STT CONTAINER SEAL",
                           "1 ABCU0000001 000038", "2 ABCU0000002 000039", "Ghi chú:")
    data = {(r.field_key,r.line_index):r.raw_value for r in repair_wood_page([],words,1,"OTHER")}
    assert data["reference.customs_declaration_no",None] == "000000012345"
    assert data["line.container_no",1] == "ABCU0000001"
    assert data["line.seal_no",2] == "000039"
    assert ("transport.seal_no",None) not in data


def test_timber_workbook_does_not_import_example_sheet():
    basic = {"name":"Mẫu số 01", "rows":[["BẢNG KÊ GỖ NHẬP KHẨU"],["Số(1):","01/2026/BKGNK"],
            ["1. Tên chủ gỗ(3):","TEST CO., LTD","MST/MSDN/CMND/CCCD(4):","0123456789"],
            ["2. Địa chỉ(5):","01 Test Road"]]}
    example = {"name":"Mẫu số 01 (2)","rows":[["BẢNG KÊ GỖ NHẬP KHẨU"],["Số(1):","...../BKGNK"],
              ["1. Tên chủ gỗ(3):","OLD CO., LTD","MST/MSDN/CMND/CCCD(4):","9876543210"]]}
    grid = {"sheets":[basic,example]}
    fields = {r.field_key:r for r in spreadsheet_rows(grid,identify_grid(grid))}
    assert fields["party.importer.tax_code"].raw_value == "0123456789"
    assert fields["party.importer.tax_code"].cell_ref == "Mẫu số 01!D3"
    assert fields["party.importer.address"].raw_value == "01 Test Road"


def _printed_lines(*lines):
    return tuple(Word(token, (x*.045, y*.045, x*.045+.04, y*.045+.012))
                 for y,line in enumerate(lines,1) for x,token in enumerate(line.split()))


def test_quarantine_registration_and_confirmation_are_distinct():
    title = _printed_lines("000241", "GIẤY ĐĂNG KÝ KIỂM DỊCH THỰC VẬT", "2.Số lượng và loại bao bì: 14 kiện")
    confirm = _printed_lines("Xác nhận của cơ quan Kiểm dịch", "Vào số số: 241/26/0201/ĐĐK , ngày 03 tháng 06 năm 2026")
    base = {r.field_key:r.raw_value for r in repair_wood_page([], title, 1, "PHYTOSANITARY_CERTIFICATE")}
    assert base["document.doc_number"] == "000241"
    assert (base["transport.packages"],base["transport.package_unit"]) == ("14","kiện")
    extra = {r.field_key:r.normalized_value for r in repair_wood_page([], confirm, 2, "OTHER")}
    assert extra["document.doc_number"] == "241/26/0201/ĐĐK"
    assert extra["document.issue_date"] == "2026-06-03"


def test_numbered_contact_blocks_do_not_bleed_into_each_other():
    rows = repair_wood_page([], _printed_lines(
        "1. Tên chủ gỗ nhập khẩu A LLC MST/MSDN/CMND/CCCD 0012345678",
        "2. Địa chỉ(5): 23 Hồ Chí Minh", "3. Số điện thoại 0123 000001 Địa chỉ E-mail: a@example.org",
        "4. Tên chủ gỗ xuất khẩu B LTD", "5. Địa chỉ(5): 11 Export Road",
        "6. Số điện thoại: Địa chỉ E-mail:"), 2, "OTHER")
    values = {r.field_key:r.raw_value for r in rows}
    assert values["party.importer.address"] == "23 Hồ Chí Minh"
    assert values["party.importer.phone"] == "0123 000001"
    assert values["party.exporter.address"] == "11 Export Road"
    assert "party.exporter.phone" not in values


def test_ocr_voyage_conflict_remains_reviewable(monkeypatch):
    from dataclasses import replace
    words = list(_printed_lines("VESSEL NAME: TEST SHIP A01N"))
    words[-1] = replace(words[-1], confidence=.17)
    monkeypatch.setattr("app.services.wood_layout.read_scan_region",
                        lambda *a, **kw: (Word("401N",words[-1].box,.94),))
    row, = repair_wood_page([], tuple(words), 1, "COMMERCIAL_INVOICE", scan_path="scan.pdf")
    assert row.raw_value == "401N" and not row.grounding_verified and row.review_status == "NEEDS_REVIEW"
    row.raw_value, row.review_status = "001N", "EDITED"
    protected, = repair_wood_page([row],tuple(words),1,"COMMERCIAL_INVOICE",scan_path="scan.pdf")
    assert protected.raw_value == "001N"


def test_carriage_hs_must_be_printed_under_the_same_measurement():
    words = _printed_lines("GROSS WEIGHT MEASUREMENT", "800KGS 3.45CBM", "HS CODE: 1234.56.7890",
                           "950KGS 3.40CBM", "TOTAL", "HS CODE: 9999.99.9999")
    rows = repair_wood_page([],words,1,"TRANSPORT_DOCUMENT")
    assert [(r.line_index,r.raw_value) for r in rows if r.field_key=="line.hs_code"] == [(1,"1234.56.7890")]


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
