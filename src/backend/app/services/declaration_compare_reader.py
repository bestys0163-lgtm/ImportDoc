"""Read labelled values from the TKN form, with extraction fallback for other layouts."""
from __future__ import annotations

import re
from datetime import datetime

from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter

from .declaration_compare import declaration_values
from .export_excel import load_mapping
from .extract import ExtractedRow, ExtractionService


EXTRA_LABELS = {
    "số container": "container_no", "số hiệu container": "container_no", "container no": "container_no",
    "số seal": "seal_no", "số niêm phong": "seal_no", "seal no": "seal_no",
    "nước xuất khẩu": "export_country_code", "country of export": "export_country_code",
    "số lượng container": "container_count", "number of containers": "container_count",
    "tên tàu": "transport_vessel", "vessel name": "transport_vessel",
    "số chuyến": "transport_voyage", "voyage no": "transport_voyage",
    "ngày hàng đến": "cargo_arrival_date", "arrival date": "cargo_arrival_date",
    "phương thức thanh toán": "payment_method", "payment method": "payment_method",
    "mã đồng tiền hóa đơn": "invoice_currency", "invoice currency": "invoice_currency",
}


def _label(value):
    return " ".join(str(value or "").casefold().strip(" .:").split())


def _vessel_and_voyage(value):
    name = str(value or "").strip()
    combined = re.fullmatch(r"(.+?)\s+((?=[A-Z0-9]*\d)[A-Z0-9]{2,12}[A-Z])", name, re.I)
    if combined and re.search(r"[A-Z]", combined[1], re.I):
        return combined[1], combined[2]
    return name, None


def _row(key, value, *, page=None, cell=None, line=None, locale=None):
    if isinstance(value, datetime):
        value = value.date().isoformat()
    return ExtractedRow(key, str(value) if value is not None else None, None, None, page,
                        None, cell, None, "CELL" if cell else "TEXT_LAYER", True,
                        "UNREVIEWED", False, line_index=line, number_locale=locale)


def _invoice_id(value):
    # The TKN form prefixes the invoice identifier with a one-letter invoice classification.
    return re.sub(r"^[A-Z]\s+-\s+", "", str(value or "")).strip()


def _invoice_codes(value):
    match = re.fullmatch(r"\s*[A-Z]\s*-\s*([A-Z]{3})\s*-\s*([A-Z]{3})\s*-?\s*", str(value or ""))
    return match.groups() if match else (None, None)


def _tkn_excel(grid):
    sheet = next((s for s in grid["sheets"] if s["name"].upper() == "TKN"), None)
    if sheet is None:
        # A renamed worksheet is safe only after all six form anchors below match.
        sheet = next((s for s in grid["sheets"] if len(s["rows"]) >= 45 and
                      len(s["rows"][3]) >= 3 and _label(s["rows"][3][2]) == "số tờ khai"), None)
    if not sheet:
        return []
    cells = sheet["rows"]

    def read(ref):
        row, column = coordinate_to_tuple(ref)
        return cells[row - 1][column - 1] if row <= len(cells) and column <= len(cells[row - 1]) else None

    layout = {"C4": "Số tờ khai", "C9": "Người nhập khẩu", "C21": "Người xuất khẩu",
              "C30": "Số vận đơn", "C41": "Số hóa đơn", "C45": "Tổng trị giá hóa đơn"}
    if any(str(read(ref) or "").strip().casefold() != label.casefold() for ref, label in layout.items()):
        return []
    mapping, _ = load_mapping("tokhai_import_v1")
    template = mapping["sheets"]["TKN"]
    rows = []

    def add(key, ref, value, line=None, sheet_name=None):
        # The Vietnamese print form uses comma decimals. Native Excel numbers
        # already carry their magnitude independently from their display format.
        locale = "period_decimal" if isinstance(value, (float, int)) else "comma_decimal"
        rows.append(_row(key, value, cell=f'{sheet_name or sheet["name"]}!{ref}', line=line, locale=locale))

    for ref, spec in template["scalars"].items():
        key = spec["field"]
        value = read(ref)
        if key == "declaration.exporter_address" and ref == "H25" and read("D25") == "Địa chỉ":
            address_cells = ("H25", "U25", "H26", "U26")
            if read("D26") in (None, ""):
                pieces = [(address_ref, read(address_ref)) for address_ref in address_cells if read(address_ref)]
                if pieces:
                    location = f"{pieces[0][0]}:{pieces[-1][0]}" if len(pieces) > 1 else pieces[0][0]
                    add(key, location, " ".join(str(part) for _, part in pieces))
                    continue
        if key == "declaration.invoice_no":
            value = _invoice_id(value)
        if key == "declaration.invoice_terms":
            term, currency = _invoice_codes(value)
            add("declaration.invoice_currency", ref, currency)
            value = term or value
        if key == "declaration.transport_vessel":
            value, voyage = _vessel_and_voyage(value)
            add("declaration.transport_voyage", ref, voyage)
        add(key, ref, value)
    if _label(read("X75")) == "tổng số dòng hàng của tờ khai":
        add("declaration.goods_line_count", "AF75", read("AF75"))
    # Enumerate actual labelled goods blocks, including pages beyond the template's capacity.
    block = template["line_blocks"]
    first_row = block["block_starts"][0]
    def read_goods(goods_sheet):
        grids = goods_sheet["rows"]

        def at(ref):
            row, column = coordinate_to_tuple(ref)
            return grids[row - 1][column - 1] if row <= len(grids) and column <= len(grids[row - 1]) else None

        for row in range(1, len(grids) - 2):
            sequence = re.fullmatch(r"<(\d+)>", str(at(f"C{row}") or "").strip())
            if not sequence:
                continue
            if (_label(at(f"C{row + 1}")) not in {"mã số hàng hóa", "hs code"}
                    or _label(at(f"C{row + 2}")) not in {"mô tả hàng hóa", "goods description", "description of goods"}):
                continue
            fields = {**block["columns"], "AE155": {"field": "goods.unit_price_unit"}}
            for ref, spec in fields.items():
                column, original_row = re.fullmatch(r"([A-Z]+)(\d+)", ref).groups()
                actual = f"{column}{row + int(original_row) - first_row}"
                value = at(actual)
                identity = (int(sequence[1]), spec["field"])
                if value not in (None, "", "-", "—", "/") and identity not in read_goods_fields:
                    read_goods_fields.add(identity)
                    add(spec["field"], actual, value, int(sequence[1]), goods_sheet["name"])

    read_goods_fields = set()
    read_goods(sheet)
    for goods_sheet in grid["sheets"]:
        if goods_sheet["name"].upper() in {"HANG", "HANG_NK"}:
            read_goods(goods_sheet)

    for index, row in enumerate(cells, 1):
        for position, label in enumerate(row):
            key = EXTRA_LABELS.get(_label(label))
            if not key or key in {"container_count", "cargo_arrival_date", "payment_method"}:
                continue  # read from the mapped fields where the TKN layout already specifies the cell
            occupied = [(column, value) for column, value in enumerate(row[position + 1:], position + 2)
                        if value not in (None, "")]
            if len(occupied) == 1:
                column, value = occupied[0]
                add(f"declaration.{key}", f"{get_column_letter(column)}{index}", value)
    return rows


def _tkn_pdf(pages):
    if not pages or not re.search(r"\btờ khai (?:bổ sung )?hàng hóa nhập khẩu\b", _label(pages[0])):
        return []
    rows = []
    goods_index = 0
    party_fields = {"tên": "name", "mã": "tax_code", "địa chỉ": "address", "mã nước": "country_code"}
    party_sections = {"người nhập khẩu": "importer", "người xuất khẩu": "exporter"}
    for page, content in enumerate(pages, 1):
        lines = [line.strip() for line in content.splitlines()]
        party = None
        goods = False
        waybills = []
        waybill_slots = False
        invoice = False

        def add(key, value, *, item=False):
            rows.append(_row(("goods." if item else "declaration.") + key, value, page=page,
                             line=goods_index if item else None, locale="comma_decimal"))

        for i, line in enumerate(lines):
            if not line:
                continue
            if re.fullmatch(r"<\d+>", line):
                goods = True
                goods_index += 1
            parts = re.split(r"\s{2,}", line)
            labels = [_label(part) for part in parts]
            label = labels[0]
            value = parts[1] if len(parts) > 1 else ""
            if re.search(r"(?:PH[ƯU][ƠO]NG TH[ỨU]C THANH TO[ÁA]N|PAYMENT METHOD)\s*[:：]", line, re.I):
                add("valuation_shipper_note", line)
            elif label in {"chi tiết khai trị giá", "phần ghi chú"}:
                note = [value] if value else []
                for following in lines[i + 1:]:
                    if not following or re.search(r"\s{2,}", following):
                        break
                    note.append(following)
                if note:
                    add("valuation_shipper_note", " ".join(note))
            for position, part in enumerate(labels[:-1]):
                extra_key = EXTRA_LABELS.get(part)
                if extra_key:
                    add(extra_key, parts[position + 1])
            if "phương tiện vận chuyển" in labels:
                following = re.split(r"\s{2,}", lines[i + 1]) if i + 1 < len(lines) else []
                tail = parts[labels.index("phương tiện vận chuyển") + 1:] or following
                transport = re.fullmatch(r"(?:\d{1,2}\s+)?\d{4,6}\s+(.+)", " ".join(tail))
                if transport:
                    vessel, voyage = _vessel_and_voyage(transport[1])
                    add("transport_vessel", vessel)
                    add("transport_voyage", voyage)
            if "tổng số dòng hàng của tờ khai" in labels:
                index = labels.index("tổng số dòng hàng của tờ khai")
                if index + 1 < len(parts):
                    add("goods_line_count", parts[index + 1])
            if label in party_sections:
                party = party_sections[label]
            elif label.startswith(("người ", "số vận đơn", "đại lý hải quan")):
                party = None
            if party and value and label in party_fields:
                if label == "địa chỉ":
                    # The print form can place the first line of the address
                    # above the label when the address cells are vertically centred.
                    prefix = ""
                    if i >= 2 and _label(re.split(r"\s{2,}", lines[i - 2])[0]) == "mã bưu chính":
                        possible_prefix = re.split(r"\s{2,}", lines[i - 1])
                        if _label(possible_prefix[0]) not in party_fields:
                            prefix = lines[i - 1]
                    value = " ".join(" ".join([prefix, *parts[1:]]).split())
                add(f"{party}_{party_fields[label]}", value)

            for port_label, key in (("địa điểm xếp hàng", "loading_port"), ("địa điểm dỡ hàng", "discharge_port")):
                if port_label in labels:
                    index = labels.index(port_label)
                    if index + 1 < len(parts):
                        add(f"{key}_code", parts[index + 1])
                    if index + 2 < len(parts):
                        add(f"{key}_name", parts[index + 2])
            if label == "số vận đơn":
                waybill_slots = True
            elif not re.match(r"^[1-5](?:\s|$)", line):
                waybill_slots = False
            elif waybill_slots:
                left_column = re.split(r"\s{2,}(?=Địa điểm |Phương tiện |Ngày )", line, maxsplit=1)[0]
                number = re.fullmatch(r"[1-5]\s+([A-Za-z0-9][A-Za-z0-9./_-]+)", left_column)
                if number:
                    waybills.append(number[1])
            if label == "số hóa đơn":
                invoice = True
                add("invoice_no", _invoice_id(value))
            elif label == "ngày phát hành" and invoice:
                add("invoice_date", value)
            elif label == "tổng trị giá hóa đơn" and len(parts) >= 3:
                term, currency = _invoice_codes(value)
                add("invoice_terms", term)
                add("invoice_currency", currency)
                add("invoice_total", parts[2])
            elif label.startswith(("tổng trọng lượng hàng (gross)", "tổng trọng lượng hàng (net)")):
                key = "gross_weight" if "(gross)" in label else "net_weight"
                weight = re.match(r"([\d.,]+)\s+([A-Z]{1,5})(?:\s|$)", " ".join(parts[1:]))
                if weight:
                    add(key, weight[1])
                    add(key + "_unit", weight[2])
            elif label == "số lượng" and not goods and not invoice:
                package = re.match(r"([\d.,]+)(?:\s+([A-Z0-9]{1,4}))?(?:\s|$)", " ".join(parts[1:]))
                if package:
                    add("package_count", package[1])
                    add("package_unit", package[2])
            if not goods:
                continue
            if label in {"mã số hàng hóa", "mã sốhàng hóa"}:
                add("hs_code", value, item=True)
            if label == "mô tả hàng hóa":
                continuation = []
                for following in lines[i + 1:]:
                    if not following or re.search(r"\s{2,}", following) or following.startswith("<"):
                        break
                    continuation.append(following)
                add("description", " ".join([value, *continuation]), item=True)
            if label in {"tên hàng", "goods name", "product name"}:
                add("name", value, item=True)
            if label in {"trị giá hóa đơn", "invoice line amount", "invoice amount"} and value:
                add("invoice_amount", value, item=True)
            for name, key in (("mã quản lý riêng", "private_management_code"),
                              ("nước xuất xứ", "origin_country_code"),
                              ("số lượng (1)", "quantity_1"), ("số lượng (2)", "quantity_2"),
                              ("đơn giá hóa đơn", "unit_price")):
                if name not in labels:
                    continue
                tail = parts[labels.index(name) + 1:]
                if not tail:
                    continue
                if key == "unit_price" or key.startswith("quantity_"):
                    tail = " ".join(tail).split()
                add(key, tail[0], item=True)
                if key.startswith("quantity_") and len(tail) >= 2:
                    add(f"{key}_unit", tail[1], item=True)
                if key == "unit_price" and len(tail) >= 3:
                    add("unit_price_currency", tail[1], item=True)
                    add("unit_price_unit", tail[2], item=True)
        for bill in dict.fromkeys(waybills):
            add("bill_of_lading_no", bill)
    return rows


async def read_declaration_comparison(llm, filename, path, parsed):
    grid = parsed["grid"]
    rows = _tkn_excel(grid) if grid is not None else _tkn_pdf(parsed["pages"])
    reference = declaration_values(rows, excel=grid is not None)
    if rows:
        declared_counts = {int(row.raw_value) for row in rows if row.field_key == "declaration.goods_line_count"
                           and row.raw_value and re.fullmatch(r"[0-9]{1,5}", row.raw_value.strip())}
        complete_goods = len(reference[1]) >= max(declared_counts, default=0)
        has_scan = grid is None and any(len(page.strip()) < 30 for page in parsed["pages"])
        if reference[0].get("invoice_no") and complete_goods and not has_scan and (reference[1] or grid is not None):
            return reference
    fallback_rows = await ExtractionService(llm)._extract_declaration(
        "CUSTOMS_DECLARATION", filename, path, parsed["pages"], grid, comparison=True
    )
    fallback_header, fallback_goods = declaration_values(fallback_rows, excel=grid is not None)
    native_header, native_goods = reference
    header = {**fallback_header, **{key: value for key, value in native_header.items() if value}}
    return header, fallback_goods if len(fallback_goods) > len(native_goods) else native_goods
