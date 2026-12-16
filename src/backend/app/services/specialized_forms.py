"""Read the printed fields of customs supervision lists and timber schedules."""
from __future__ import annotations

import re

from openpyxl.utils import get_column_letter


def supervision_cells(lines):
    from .offline import folded
    from .wood_layout import _capture

    values = [" ".join(w.text for w in row) for row in lines]
    title = folded(" ".join(values[:18]))
    if "DANH SACH CONTAINER" not in title or "KHU VUC GIAM SAT HAI QUAN" not in title:
        return []
    cells = []
    patterns = (
        (r"^(Hải quan .+)$", "document.issuer"),
        (r"^(Ngày \d{1,2} tháng \d{1,2} năm \d{4})$", "document.issue_date"),
        (r"Đơn vị XNK:\s*([^|]+)$", "party.importer"),
        (r"Mã số thuế:\s*(\d{10}(?:-\d{3})?)\b", "party.importer.tax_code"),
        (r"Số tờ khai:\s*(\d{8,16})\b", "reference.customs_declaration_no"),
        (r"Ngày tờ khai:\s*(\d{1,2}/\d{1,2}/\d{4}(?:\s*-\s*\d{1,2}/\d{1,2}/\d{4})?)", "compliance.declaration_date"),
        (r"Trạng thái tờ khai:\s*(.+?)(?=\s+\d+\.\s*Luồng:|$)", "compliance.declaration_status"),
        (r"Luồng:\s*(\S+)$", "compliance.channel"),
        (r"Số quản lý hàng hóa:\s*([A-Z0-9/-]+)$", "compliance.cargo_management_no"),
    )
    table = False
    containers = []
    for i, (row, value) in enumerate(zip(lines, values)):
        if re.match(r"^Ghi chú", value, re.I):
            break
        for pattern, key in patterns:
            cells.extend(_capture(row, pattern, [key]))
        if "CONTAINER" in value and i > 10:
            table = True
        if table:
            equipment = _capture(row, r"^(\d+)\s+([A-Z]{3}U\d{7})(?:\s+([A-Z0-9-]{5,18}))?(?:\s|$)",
                                 ["line.no","line.container_no","line.seal_no"], len(containers)+1)
            if equipment:
                containers.append(equipment)
        if re.search(r"Chi cục hải quan giám sát:", value, re.I):
            cells.extend(_capture(row, r"Chi cục hải quan giám sát:\s*(.+?)(?:\s+-\s+\d[A-Z0-9]+:|$)",
                                  ["compliance.supervising_customs_office"]))
        if "Loại hình:" in value:
            continuation = next((line for line in lines[i+1:i+4] if re.fullmatch(
                r"xuất khẩu", " ".join(w.text for w in line), re.I)), [])
            cells.extend(_capture(row + continuation, r"Loại hình:\s*(.+)$", ["compliance.procedure"]))
    for equipment in containers:
        cells.extend(equipment)
    if len(containers) == 1:
        from dataclasses import replace

        for cell in containers[0]:
            if cell.key in {"line.container_no","line.seal_no"}:
                cells.append(replace(cell,key=cell.key.replace("line.", "transport."),row=None))
    return cells


_FORM_NUMBER = re.compile(r"\b\d{1,8}(?:/[A-Z0-9-]{1,14})*/BK(?:SP)?GNK\b", re.I)
_MASS = re.compile(r"(\d[\d.,]*)\s*(M3|M³|CBM)\s*/\s*(\d[\d.,]*)\s*(KGS?|KGM)\b", re.I)


def timber_sheets(grid):
    from .offline import folded

    selected = []
    for sheet in grid["sheets"]:
        header = [str(value).strip() for row in sheet["rows"][:11] for value in row if value is not None]
        if not any(folded(v) in {"BANG KE GO NHAP KHAU", "BANG KE SAN PHAM GO NHAP KHAU"} for v in header):
            continue
        # Templates and examples with a blank form number can contain old sample shipments.
        if any(_FORM_NUMBER.search(v) for v in header):
            selected.append(sheet)
    return selected


def timber_sheet_rows(sheets):
    from .extract import ExtractedRow, normalize_field_value
    from .fields import ALL_FIELD_SPECS, is_critical
    from .offline import folded

    output = []
    line_index = 0
    headers = (
        (r"TEN CHU GO XUAT KHAU", "party.exporter"),
        (r"TEN CHU GO", "party.importer"),
        (r"SO VAN DON", "transport.waybill_no"),
        (r"SO HOA DON", "reference.invoice_no"),
        (r"MA SO TO KHAI|SO TO KHAI", "reference.customs_declaration_no"),
        (r"CANG/CUA KHAU XUAT KHAU", "transport.loading_port"),
        (r"CANG/CUA KHAU NHAP KHAU", "transport.destination_port"),
        (r"QUOC GIA(?:, VUNG LANH THO)? XUAT KHAU", "transport.export_country_code"),
    )
    for sheet in sheets:
        def emit(key, value, row, col, item=None):
            spec = ALL_FIELD_SPECS.get(key)
            normalized, unit = normalize_field_value(spec, value, "period_decimal") if spec else (value, None)
            if value and not value.startswith(("#", "...")):
                output.append(ExtractedRow(key, value, normalized, unit, None, None,
                    f'{sheet["name"]}!{get_column_letter(col+1)}{row+1}', None, "CELL", bool(normalized),
                    "UNREVIEWED" if normalized else "NEEDS_REVIEW", is_critical(key), line_index=item,
                    section_type="OTHER", source_row_index=row+1,
                    evidence_state="FACT_VERIFIED" if normalized else "EVIDENCE_LOCATED"))

        columns = {}
        role = None
        for i, row in enumerate(sheet["rows"]):
            values = [(j,str(v).strip()) for j,v in enumerate(row) if v is not None and str(v).strip()]
            if not values:
                continue
            first = folded(values[0][1])
            if re.match(r"^[BC]\.\s|^GHI CHU:|^CHUNG TOI", first):
                break
            if re.match(r"^\d+\.\s*THONG TIN CHI TIET", first):
                columns.clear()
            subhead = {}
            for j,value in values:
                for pattern,key in (
                    (r"^TEN TIENG ANH", "line.description"), (r"^TEN KHOA HOC", "line.scientific_name"),
                    (r"^QUOC GIA.*NOI KHAI THAC", "line.harvest_country"),
                    (r"^DAI$", "line.timber_length"), (r"^RONG$", "line.timber_width"),
                    (r"^DUONG KINH HOAC CHIEU DAY", "line.spec"),
                    (r"^SO LUONG \(", "line.quantity"), (r"^KHOI LUONG/ TRONG LUONG", "mass"),
                ):
                    if re.search(pattern,folded(value)):
                        subhead[j] = key
            if subhead:
                columns.update(subhead)
                continue
            is_total = first.rstrip(":") == "TONG"
            if columns and (re.fullmatch(r"\d+", first) or is_total):
                if not any(j in columns for j,_ in values):
                    continue
                if not is_total:
                    line_index += 1
                for j,value in values:
                    field = columns.get(j)
                    if field == "mass" and (match := _MASS.fullmatch(value)):
                        fields = (("transport.volume_cbm","transport.volume_unit","timber.declared_weight",
                                   "timber.declared_weight_unit") if is_total else
                                  ("line.volume","line.volume_unit","line.declared_weight","line.declared_weight_unit"))
                        for key, text in zip(fields,match.groups()):
                            emit(key,text,i,j,None if is_total else line_index)
                    elif field == "line.quantity" and (match := re.fullmatch(r"(\d[\d.,]*)(?:\s+(kiện|bó|PCS))?",value,re.I)):
                        emit("transport.goods_quantity" if is_total else field,match[1],i,j,None if is_total else line_index)
                        if match[2]:
                            emit("transport.goods_unit" if is_total else "line.unit",match[2],i,j,None if is_total else line_index)
                    elif field and field != "mass" and not is_total:
                        emit(field,value,i,j,line_index)
                continue
            if i >= 32 or columns:
                continue
            for n,(j,value) in enumerate(values):
                label = re.sub(r"^\d+\.\s*", "", folded(value))
                following = values[n+1] if n+1<len(values) else None
                if match := _FORM_NUMBER.search(value):
                    emit("document.doc_number",match[0],i,j)
                if label.startswith("MST/MSDN") and following and re.fullmatch(r"\d{10}(?:-\d{3})?",following[1]):
                    emit(f"party.{role or 'importer'}.tax_code",following[1],i,following[0])
                if following and not following[1].endswith(":") and ":" in value:
                    key = next((k for pattern,k in headers if re.match(pattern,label)), None)
                    if key in {"party.importer","party.exporter"}:
                        role = key.split(".")[1]
                    if key is None and role and label.startswith("DIA CHI") and "EMAIL" not in label:
                        key = f"party.{role}.address"
                    if key is None and role and label.startswith("SO DIEN THOAI") and re.fullmatch(r"\+?[\d ()-]{7,22}",following[1]):
                        key = f"party.{role}.phone"
                    if key:
                        emit(key,following[1],i,following[0])
    return output
