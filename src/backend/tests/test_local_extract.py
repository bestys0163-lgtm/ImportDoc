from types import SimpleNamespace

import pytest

from app.config import load_settings
from app.services.extract import ExtractionService
from app.services.llm import LLMClient
from app.services.local_commercial import apply_commercial_table
from app.services.local_extract import LocalPage, extract_local
from app.services.local_transport import apply_shipping_table
from app.services.schemas import ExtractionOut


def test_local_config_needs_no_key_or_remote_provider(config_file):
    config = load_settings(config_file, {"IMPORTDOC_LLM_PROVIDER": "ollama"}).llm
    assert config.api_key == "ollama"
    assert config.base_url == "http://127.0.0.1:11434/v1"
    assert config.extract_model == config.vision_model == config.text_model
    for invalid in ({"OLLAMA_BASE_URL": "https://example.com/v1"}, {"OLLAMA_MODEL": "gpt-oss:20b-cloud"},
                    {"IMPORTDOC_LLM_PROVIDER": "typo"}):
        with pytest.raises(ValueError):
            load_settings(config_file, {"IMPORTDOC_LLM_PROVIDER": "ollama", **invalid})


async def test_local_verifies_source_and_keeps_printed_id(tmp_path):
    config = load_settings(environ={"IMPORTDOC_LLM_PROVIDER": "ollama"}).llm
    client = LLMClient(config)
    async def reply(**request):
        assert request["model"] == config.text_model
        assert request["response_format"]["type"] == "json_schema"
        assert request["reasoning_effort"] == "none"
        text = '{"doc_number":"99","total_amount":"12","line_items":[{"hs_code":"123456"}]}'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason="stop")])

    client.client.chat.completions.create = reply
    service = ExtractionService(client)
    path = tmp_path / "test.pdf"
    pages = ["COMMERCIAL INVOICE\nInvoice No.: 00123\nGoods: 12.35 USD\n" + "sample " * 20]
    classified = await service.classify_document(path.name, path, pages)
    assert classified.doc_type == "COMMERCIAL_INVOICE"
    rows = await service.extract_sections(path.name, path, pages, classified.sections, classified.doc_type)
    assert [(row.field_key, row.raw_value) for row in rows] == [("document.doc_number", "00123")]
    await client.client.close()


def test_commercial_totals_check_qty_and_scope_before_applying():
    table = """Unit Price  |  Amount
    Description of goods  |  Quantity
    (USD)  |  (USD)
    BLUE PAPER
    1  |  2,500.00  |  MTK  |  0.320  |  800.00
    800MM
    TOTAL  |  2500.00 MTK  |  800.00"""
    result = ExtractionOut()
    apply_commercial_table(table, "COMMERCIAL_INVOICE", result)
    assert result.total_amount.value == "800.00"
    assert result.line_items[0].quantity.value == "2,500.00"
    assert result.line_items[0].spec.value == "800MM"
    assert result.line_items[0].unit_price.value == "0.320"
    assert result.line_items[0].currency.value == "USD"
    ambiguous = ExtractionOut()
    apply_commercial_table(table.replace("2500.00 MTK", "2600.00 MTK"), "COMMERCIAL_INVOICE", ambiguous)
    assert not ambiguous.line_items


def test_single_packing_row_and_table_heading_are_not_two_goods():
    table = """Q'TY | Q'TY | GW | NW
    DESCRIPTION
    PACKAGES | KGS | KGS
    BLUE PAPER
    3 | 300 MTK | 400.5 | 390.0
    3 | TOTAL | 300 MTK | 400.5 | 390.0"""
    result = ExtractionOut(line_items=[{"description": "PACKAGES"}, {"description": "BLUE PAPER"}])
    apply_commercial_table(table, "PACKING_LIST", result)
    assert len(result.line_items) == 1
    assert result.line_items[0].quantity.value == "300"
    assert result.net_weight.value == "390.0"
    assert result.gross_weight.value == "400.5"


def test_stacked_arrival_notice_columns_bind_to_seal_and_weight():
    text = """40HQ | 1200 | 14 ABCD1234567 FCL | 14 1200 KG WOOD
    KG Bundles | 004211 | Bundles 11.008 CBM"""
    result = ExtractionOut()
    apply_shipping_table(result, "ARRIVAL_NOTICE", text, {"ABCD1234567": "004211"})
    [item] = result.line_items
    assert item.seal_no.value == "004211"
    assert item.package_count.value == "14"
    assert item.package_unit.value == "Bundles"
    assert item.gross_weight.value == "1200"
    assert item.volume.value == "11.008"
    assert not item.quantity.value
    conflict = ExtractionOut()
    apply_shipping_table(conflict, "ARRIVAL_NOTICE", text, {"ABCD1234567": "004212"})
    assert not conflict.line_items


async def test_real_values_in_wrong_scope_are_not_kept():
    class Model:
        async def complete_json_validated(self, *args, **kwargs):
            return ExtractionOut(master_waybill_no="AB003", house_waybill_no="Z011", gross_weight="250",
                                 arrival_date="10 Apr 2026", line_items=[{"net_weight": "310 KG"}])

    text = """CALL SIGN: AB003
    BILL OF LADING NO.: Z011
    Issue Date: 10 Apr 2026
    TOTAL NUMBER OF CONTAINERS: 2
    250 KG
    310 KG"""
    extracted = await extract_local(Model(), LocalPage(text), "TRANSPORT_DOCUMENT",
                                    ["waybill_no"], ["net_weight"], None)
    assert extracted.waybill_no.value == "Z011"
    assert not extracted.master_waybill_no.value and not extracted.house_waybill_no.value
    assert not extracted.arrival_date.value
    assert not extracted.gross_weight.value
    assert not extracted.line_items[0].net_weight.value


async def test_complete_printed_declaration_needs_no_model_and_keeps_page_numbers(tmp_path):
    service = ExtractionService(SimpleNamespace(local=True))
    pages = [
        "Tờ khai hàng hóa nhập khẩu\nNgười nhập khẩu\nMã  00123\nSố hóa đơn  A - 0007\n"
        "Tổng số dòng hàng của tờ khai  1",
        "<1>\nMã số hàng hóa  00123456\nMô tả hàng hóa  BLUE PAPER",
    ]
    rows = await service._extract_declaration("CUSTOMS_DECLARATION_SCAN", "d.pdf", tmp_path / "d.pdf",
                                              pages, None, [3, 4])
    values = {r.field_key: (r.raw_value, r.page) for r in rows}
    assert values["declaration.importer_tax_code"] == ("00123", 4)
    assert values["declaration.invoice_no"] == ("0007", 4)
    assert values["goods.hs_code"] == ("00123456", 5)


def test_local_xlsx_preserves_printed_identifiers_without_changing_gateway(tmp_path):
    from openpyxl import Workbook
    from app.services.ingest import parse_document

    book = Workbook()
    cell = book.active["B2"]
    cell.value, cell.number_format = 123, "000000"
    path = tmp_path / "test.xlsx"
    book.save(path)
    assert parse_document(path, preserve_zero_padding=True)["grid"]["sheets"][0]["rows"][1][1] == "000123"
    assert parse_document(path)["grid"]["sheets"][0]["rows"][1][1] == 123
