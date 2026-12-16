"""Printed timber-shipment tables. Keep physical rows separate from their totals."""
from __future__ import annotations

import re

from .fields import ALL_FIELD_SPECS, is_critical
from .local_transport import container_pairs
from .lumber_bundles import BundleCell
from .source_layout import Word, bounds, visual_rows
from .wood_commercial import commercial_cells


def _capture(row, pattern, mapping, line=None, locale=None):
    """Locate each captured string in its own printed cell, including '45911KGS'."""
    text = " ".join(w.text for w in row)
    match = re.search(pattern, text, re.I)
    if not match:
        return []
    result = []
    for group, key in enumerate(mapping, 1):
        if not key or not match[group]:
            continue
        start, end = match.span(group)
        pos, words = 0, []
        for word in row:
            if pos < end and pos + len(word.text) > start:
                words.append(word)
            pos += len(word.text) + 1
        if words:
            cell = BundleCell.from_words(key, words, line, locale=locale)
            result.append(BundleCell(key, match[group].strip(), cell.box, cell.confidence, line, locale=locale))
    return result


def _cn_export(lines):
    """Read labelled export boxes. Standard container units are not a container count."""
    cells = []
    line = 0
    for i, row in enumerate(lines):
        text = " ".join(w.text for w in row)
        cells.extend(_capture(row, r"海关编号[：:]\s*(\d{18})\b", ["document.doc_number"]))
        cells.extend(_capture(row, r"境内发货人\(([A-Z0-9]{15,20})\)", ["party.exporter.tax_code"]))
        cells.extend(_capture(row, r"集装箱标箱数及号码[：:]\s*\d+;([A-Z]{3}U\d{7});", ["transport.container_no"]))
        if i+1 >= len(lines):
            continue
        below = lines[i+1]
        if "境内发货人" in text and "出境关别" in text:
            cells.extend(_capture(below, r"^(\S+公司)\s", ["party.exporter"]))
        if "运输工具名称及航次号" in text and "提运单号" in text:
            cells.extend(_capture(below, r"^(.+?)\s+水路运输\s+(.+?)/([A-Z0-9.-]+)\s+([A-Z0-9-]+)$",
                                  ["party.consignee", "transport.vessel","transport.voyage","transport.waybill_no"]))
        if "合同协议号" in text:
            cells.extend(_capture(below, r"^([A-Z0-9/-]+)\s", ["reference.contract_no"]))
        if re.search(r"件数\s*毛重\(千克\)\s*净重\(千克\)\s*成交方式", text):
            cells.extend(_capture(below, r"^(\S+)\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+([A-Z]{3})\b",
                                  ["transport.package_unit","transport.packages","transport.gross_weight_kg",
                                   "transport.net_weight_kg","transport.invoice_terms"], locale="period_decimal"))
            cells.extend(_capture(row, r"毛重\((千克)\)\s*净重\((千克)\)",
                                  ["transport.gross_weight_unit","transport.net_weight_unit"]))
        if re.match(r"^\d+\s+\d{10}\s*[\u4e00-\u9fff]", text):
            line += 1
            cells.extend(_capture(row, r"^\d+\s+(\d{10})\s*([^\s]+)\s+(\d+(?:\.\d+)?)(千克|件|米|套)\s+([\d.]+)\s",
                                  ["line.hs_code","line.description","line.quantity","line.unit","line.unit_price"],
                                  line, "period_decimal"))
            cells.extend(_capture(below, r"\s([\d.]+)\s+\(([A-Z]{3})\)\s+\([A-Z]{3}\)",
                                  ["line.amount","line.origin_country_code"], line, "period_decimal"))
    return cells


def _wood_form(lines):
    """Vietnamese quarantine forms and Bảng kê gỗ nhập khẩu."""
    text = "\n".join(" ".join(w.text for w in row) for row in lines)
    if not re.search(r"kiểm dịch thực vật|khối lượng cả bì|chủ gỗ nhập khẩu|thông tin chi tiết gỗ|chủ gỗ nhập khẩ", text, re.I):
        return []
    fields = []
    rules = [
        (r"(?:BILL|Số vận đơn[^:]*):\s*([A-Z0-9/-]{6,})", "transport.waybill_no"),
        (r"Số ho[áa] đơn:\s*(\S+)", "reference.invoice_no"),
        (r"(?:Nước xuất khẩu|vùng lãnh thổ xuất khẩu):\s*([A-Z]{2,3})\b", "transport.export_country_code"),
        (r"(?:Cửa khẩu xuất|Cảng/cửa khẩu xuất khẩu):\s*(.+)$", "transport.loading_port"),
        (r"(?:Cửa khẩu nhập|Cảng/cửa khẩu nhập khẩu):\s*(.+)$", "transport.destination_port"),
        (r"Khối lượng tịnh:\s*([\d.,]+)\s*(?:ki\s*lô\s*gam|kilogam|kg)\b", "transport.net_weight_kg"),
        (r"Khối lượng cả bì:\s*([\d.,]+)\s*(?:ki\s*lô\s*gam|kilogam|kg)\b", "transport.gross_weight_kg"),
        (r"Khối lượng tịnh:\s*[\d.,]+\s*(ki\s*lô\s*gam|kilogam|kg)\b", "transport.net_weight_unit"),
        (r"Khối lượng cả bì:\s*[\d.,]+\s*(ki\s*lô\s*gam|kilogam|kg)\b", "transport.gross_weight_unit"),
        (r"^Nơi đi:\s*(.+)$", "transport.receipt_place"),
        (r"^Nơi đến:\s*(.+)$", "transport.delivery_place"),
        (r"(?:Số lượng và loại bao bì|Số lượng):\s*(\d+)\s+kiện", "transport.packages"),
        (r"Tên khoa học:\s*(.+)$", "line.spec"),
        (r"^(?:\d+[.)]\s*)?Tên hàng:\s*(.+)$", "line.description"),
        (r"cá nhân xuất khẩu:\s*(.+)$", "party.exporter"),
        (r"cá nhân nhập khẩu:\s*(.+)$", "party.importer"),
        (r"Cơ sở sản xuất:\s*(.+)$", "party.producer"),
        (r"(?:MST:|MST/MSDN/CMND/CCCD)\s*(\d{10,13})\b", "party.importer.tax_code"),
        (r"Tên chủ gỗ xuất khẩ[u:]?\s*(.+)$", "party.exporter"),
        (r"Tên chủ gỗ nhập khẩ[u:]?\s*(.+?)\s+MST/", "party.importer"),
        (r"(?:Số\(1\)|Vào số số):\s*([\w/-]+)", "document.doc_number"),
        (r"(?:^|\s)(ngày \d{1,2} tháng \d{1,2} năm \d{4})", "document.issue_date"),
    ]
    role = None
    for row in lines:
        label = " ".join(w.text for w in row).casefold()
        if label.startswith("địa chỉ:") and role:
            fields.extend(_capture(row, r"^Địa chỉ:\s*(.+)$", ["party." + role + ".address"]))
        role = next((name for suffix, name in (
            ("cơ sở sản xuất:", "producer"), ("cá nhân xuất khẩu:", "exporter"),
            ("cá nhân nhập khẩu:", "importer")) if suffix in label), None)
        for pattern, key in rules:
            fields.extend(_capture(row, pattern, [key], 1 if key.startswith("line.") else None, "comma_decimal"))
        # A certificate's unqualified mass is neither gross nor net.
        fields.extend(_capture(row, r"^Khối lượng:\s*([\d.,]+)\s+(kilogam)\b",
                               ["transport.goods_quantity", "transport.goods_unit"], locale="comma_decimal"))
    if "thông tin chi tiết gỗ" in text.lower():
        for i, row in enumerate(lines):
            total = _capture(row, r"^Tổng:\s*(\d+)\s+([A-Z]{2,4})\s+([\d.,]+)\s*KG",
                             ["transport.packages", "transport.package_unit", "transport.goods_quantity"],
                             locale="period_decimal")
            if total and i:
                fields.extend(total)
                fields.extend(_capture(lines[i-1], r"^([\d.,]+)\s*(M3|M³)\s*/",
                                       ["transport.volume_cbm", "transport.volume_unit"], locale="period_decimal"))
                fields.extend(_capture(row, r"\d\s*(KG)", ["transport.goods_unit"]))
            fields.extend(_capture(row, r"\b(\d+(?:[.,]\d+)?\s*mm)\s+\d+\s+[A-Z]+\b", ["line.spec"], 1))
            # Only use the explicit line, never the unlabelled weight as gross.
            if re.search(r"\bmm\s+\d+\s+[A-Z]{2,4}\b", " ".join(w.text for w in row), re.I):
                fields.extend(_capture(row, r"\bmm\s+(\d+)\s+([A-Z]{2,4})\b",
                                       ["line.package_count", "line.package_unit"], 1))
    return fields


def _phyto(lines):
    fields = []
    for row in lines:
        fields.extend(_capture(row, r"^\W*(\d+(?:\.\d+)?)\s*(M3|CBM)\s*/\W*(\d+(?:\.\d+)?)\s*(KGS?)$",
                               ["transport.volume_cbm","transport.volume_unit","transport.goods_quantity",
                                "transport.goods_unit"],locale="period_decimal"))
        fields.extend(_capture(row, r"^\W*(\d+)\s*(PALLETS?|BUNDLES?|PACKAGES?)$",
                               ["transport.packages","transport.package_unit"]))
        fields.extend(_capture(row, r"^([A-Z]{3}U\d{7})$",["transport.container_no"]))
        fields.extend(_capture(row, r"\b([A-Z]-[A-Z]-\d{4,}-\d+-\d+-[A-Z])\b", ["document.doc_number"]))
        fields.extend(_capture(row, r"(\d+(?:[.,]\d+)?) (Cubic Meters)\b",
                               ["transport.volume_cbm", "transport.volume_unit"], locale="period_decimal"))
        fields.extend(_capture(row, r"\(\d+\) (\d+) (BUNDLES)\b", ["transport.packages", "transport.package_unit"]))
        fields.extend(_capture(row, r"\(\d+\) ((?:[A-Z]{4}\d{7})(?: [A-Z]{4}\d{7})*)\b",
                               ["transport.container_no"]))
        fields.extend(_capture(row, r"\(\d+\) ([A-Za-z]+ [a-z]+)$", ["line.spec"], 1))
    return fields


def _carriage(lines, kind):
    fields = []
    for i, row in enumerate(lines):
        text = " ".join(w.text for w in row)
        if re.match(r"^TOTAL\b", text, re.I):
            for candidate in lines[i:i+2]:
                fields.extend(_capture(candidate, r"([\d.,]+)\s*(KGS?|KGM)\s+(\d+(?:[.,]\d+)?)\s*(CBM)\b",
                                       ["transport.gross_weight_kg", "transport.gross_weight_unit",
                                        "transport.volume_cbm", "transport.volume_unit"], locale="period_decimal"))
            fields.extend(_capture(row, r"^Total:?\s*(\d+)\s+(?:(BUNDLES|PACKAGES|PALLETS)\s+)?([\d.,]+)\s*(KGS?)\b",
                                   ["transport.packages", "transport.package_unit", "transport.gross_weight_kg",
                                    "transport.gross_weight_unit"], locale="period_decimal"))
            if kind == "ARRIVAL_NOTICE" and i + 1 < len(lines):
                fields.extend(_capture(lines[i+1], r"^(BUNDLES|PALLETS|PACKAGES) ([\d.,]+)\s*(CBM)\b",
                                       ["transport.package_unit", "transport.volume_cbm", "transport.volume_unit"],
                                       locale="period_decimal"))
        if kind == "TRANSPORT_DOCUMENT":
            fields.extend(_capture(row, r"^VESSEL:\s*(.+?)(?:\s+ORIGINAL\b|\s+VOYAGE:|$)", ["transport.vessel"]))
            fields.extend(_capture(row, r"^VOYAGE:\s*(\w+)", ["transport.voyage"]))
        if kind == "DELIVERY_ORDER":
            if re.search(r"consignee.{0,60}\*{2}|\*{2}\s*TAX ID:", text, re.I):
                fields.extend(_capture(row, r"\bTAX ID:\s*(\d{10}(?:-\d{3})?)\b", ["party.consignee.tax_code"]))
            if i and "PLACE OF DELIVERY" in " ".join(w.text for w in lines[i-1]).upper():
                fields.extend(_capture(row, r"^\S+\s+(.+?)\s+[a-z]{3}\s+\d{1,2}\s+\d{4}$",
                                       ["transport.delivery_place"]))
        if kind == "DELIVERY_ORDER" and re.fullmatch(r"DELIVERY ORDER \(PIN\)", text, re.I) and i+1 < len(lines):
            fields.extend(_capture(lines[i+1], r"^(\d{5,})$", ["document.doc_number"]))
        if re.search(r"BILL OF LADING NO\.?:$", text, re.I) and i + 1 < len(lines):
            fields.extend(_capture(lines[i+1], r"^([A-Z]{4}\d{6,})$", ["transport.waybill_no"]))
        fields.extend(_capture(row, r"\b(?:B/L|BILL OF LADING) NO\.?:\s*([A-Z]{4}\d{6,})\b", ["transport.waybill_no"]))
    return fields


def _bill_measurements(lines):
    """Measurements under the B/L cargo headings, not a shipment-level total."""
    start = next((i for i, row in enumerate(lines) if re.search(
        r"\bGROSS\s+WEIGHT\b.*\bMEASUREMENT\b", " ".join(w.text for w in row), re.I)), None)
    if start is None:
        return []
    groups = []
    for row in lines[start+1:]:
        text = " ".join(w.text for w in row)
        if re.search(r"\b(?:TOTAL|FREIGHT|NOTICE|SIGNED)\b", text, re.I):
            break
        cells = _capture(row, r"\b(\d+(?:[.,]\d+)?)\s*(KGS?|KGM)\s+(\d+(?:[.,]\d+)?)\s*(CBM)\b",
                         ["line.gross_weight", "line.gross_weight_unit", "line.volume", "line.volume_unit"],
                         locale="period_decimal")
        if cells:
            groups.append(cells)
    return groups if len(groups) > 1 else []


def _bill_lines(lines):
    """A continuation page can have a separate seal/quantity/weight row per container."""
    groups = []
    for i, row in enumerate(lines):
        if not any(re.fullmatch(r"[A-Z]{4}\d{7}", w.text) for w in row):
            continue
        combined = list(row)
        for following in lines[i+1:i+3]:
            if following[0].y - row[0].y > .012 or any(re.fullmatch(r"[A-Z]{4}\d{7}", w.text) for w in following):
                break
            combined.extend(following)
        cells = _capture(combined, r"\b([A-Z]{4}\d{7})\s+/?[A-Z0-9-]+ .{0,20}?(\d+) (BUNDLES|PACKAGES|PALLETS)\b.*?/"
                         r"(\d+(?:[.,]\d+)?)\s*(KGS?)\b", ["line.container_no", "line.package_count",
                         "line.package_unit", "line.gross_weight", "line.gross_weight_unit"], locale="period_decimal")
        if cells:
            cells += _capture(row, r"\b[A-Z]{4}\d{7}\s+/([A-Z0-9-]+)\b", ["line.seal_no"])
            groups.append(cells)
    return groups


def _container_details(lines, pairs):
    """Use same-row measurements or join two printed tables by unique package count."""
    items, measurements = [], []
    for i, row in enumerate(lines):
        text = " ".join(w.text for w in row)
        if not re.match(r"^TOTAL\b", text, re.I):
            cells = _capture(row, r"\b(\d+)\s+(BUNDLES|PALLETS|PACKAGES)\s+.+?\s+([\d.,]+)\s*(KGS?)\s+([\d.,]+)\s*(CBM)\b",
                             ["line.package_count", "line.package_unit", "line.gross_weight", "line.gross_weight_unit",
                              "line.volume", "line.volume_unit"], locale="period_decimal")
            if cells:
                # Description and HS may be on the next two physical lines of
                # the same package row. Never borrow from the next package.
                block = []
                for following in lines[i:i+4]:
                    if following is not row and re.search(r"\d+\s+(?:Bundles|Pallets|Packages)\b",
                                                          " ".join(w.text for w in following), re.I):
                        break
                    block.append(following)
                for n, subrow in enumerate(block):
                    hs = _capture(subrow, r"\bHS\s+CODE:\s*([\d.]{6,14})\b", ["line.hs_code"])
                    if not n or not hs:
                        continue
                    left = hs[0].box[0]
                    label = next((w for w in subrow if w.text.upper()=="HS" and w.x < left), None)
                    if label:
                        description = [w for w in block[n-1] if label.box[0]-.01 <= w.x < cells[2].box[0]]
                        if description:
                            cells.append(BundleCell.from_words("line.description", description))
                    cells.extend(hs)
                    break
                measurements.append(cells)
        found = next((w for w in row if w.text in pairs), None)
        if not found:
            continue
        seal = pairs[found.text]
        near = list(row)
        if not any(w.text == seal for w in row) and i+1 < len(lines):
            near += lines[i+1]
        seal_word = next((w for w in near if w.text == seal), None)
        if not seal_word:
            continue
        cells = [BundleCell.from_words("line.container_no", [found]), BundleCell.from_words("line.seal_no", [seal_word])]
        cells += _capture(row, r"\b(\d+) (BUNDLES|PALLETS|PACKAGES)\b", ["line.package_count", "line.package_unit"])
        if not any(c.key == "line.package_count" for c in cells) and i + 1 < len(lines):
            cargo = _capture(row, r"\b(\d+) [A-Z]{4}\d{7} FCL \1 ([\d.,]+) (KG|KGS) (.+)$",
                             ["line.package_count", "line.gross_weight", "line.gross_weight_unit", "line.description"],
                             locale="period_decimal")
            if cargo:
                cells += cargo + _capture(lines[i+1], r"(BUNDLES|PALLETS|PACKAGES) ([\d.,]+) (CBM)$",
                                          ["line.package_unit", "line.volume", "line.volume_unit"], locale="period_decimal")
        items.append(cells)
    def identity(cells):
        return tuple(c.text.upper() for c in cells if c.key in ("line.package_count", "line.package_unit"))
    for group in items:
        matches = [m for m in measurements if identity(m) == identity(group)]
        if len(matches) == 1 and sum(identity(it) == identity(group) for it in items) == 1:
            group.extend(matches[0][2:])
    return items


def _from_cell(cell, page, kind, index):
    from .extract import ExtractedRow, normalize_field_value

    spec = ALL_FIELD_SPECS.get(cell.key)
    normalized, unit = normalize_field_value(spec, cell.text, cell.locale) if spec else (cell.text, None)
    if cell.key == "document.issue_date":
        date = re.fullmatch(r"ngày (\d+) tháng (\d+) năm (\d+)", cell.text, re.I)
        if date:
            from datetime import date as calendar_date
            try:
                normalized = calendar_date(int(date[3]), int(date[2]), int(date[1])).isoformat()
            except ValueError:
                normalized = None
    verified = (cell.confidence is None or cell.confidence >= .80) and normalized is not None
    return ExtractedRow(cell.key, cell.text, normalized, cell.unit or unit, page, list(cell.box), None,
                        cell.confidence, "TEXT_LAYER" if cell.confidence is None else "IMAGE", verified,
                        "UNREVIEWED" if verified else "NEEDS_REVIEW", is_critical(cell.key), line_index=index,
                        section_type=kind, source_row_index=index, number_locale=cell.locale,
                        evidence_state="FACT_VERIFIED" if verified else "EVIDENCE_LOCATED")


def repair_wood_page(rows, words: tuple[Word, ...], page: int, kind: str):
    """Reconcile only unreviewed extraction candidates, before persistence."""
    if not words:
        return rows
    lines = visual_rows(words)
    text = "\n".join(" ".join(w.text for w in line) for line in lines)
    cells, groups = [], []
    if kind == "EXPORT_DECLARATION" and "出口货物报关单" in text:
        cells = _cn_export(lines)
    elif kind in {"SALES_CONTRACT_PO", "COMMERCIAL_INVOICE"}:
        cells = commercial_cells(words, kind)
    elif re.search(r"khối lượng cả bì|kiểm dịch thực vật|chủ gỗ nhập khẩ|thông tin chi tiết gỗ", text, re.I):
        cells = _wood_form(lines)
        if any(c.key == "transport.goods_quantity" for c in cells) and "Khối lượng:" in text and "Khối lượng cả bì:" not in text:
            rows = [r for r in rows if r.field_key not in ("transport.gross_weight_kg", "transport.gross_weight_unit")]
    elif "PHYTOSANITARY" in text.upper():
        cells = _phyto(lines)
    elif kind in {"TRANSPORT_DOCUMENT", "ARRIVAL_NOTICE", "DELIVERY_ORDER"}:
        cells = _carriage(lines, kind)
        groups = _container_details(lines, dict(container_pairs(words)))
        if groups:
            for key, field in (("transport.container_no", 0), ("transport.seal_no", 1)):
                parts = [item[field] for item in groups]
                confidence = min((p.confidence for p in parts if p.confidence is not None), default=None)
                cells.append(BundleCell(key, ", ".join(p.text for p in parts),
                                        bounds([Word(p.text, tuple(p.box)) for p in parts]), confidence))
        elif kind == "TRANSPORT_DOCUMENT":
            groups = _bill_lines(lines)
            if not groups:
                measurements = _bill_measurements(lines)
                # A quantity at the same printed position belongs to this row,
                # even if the next page carrying the explicit total is missing.
                for detail in measurements:
                    for cell in (detail[0], detail[2]):
                        key = "transport.gross_weight_kg" if cell.key == "line.gross_weight" else "transport.volume_cbm"
                        rows = [r for r in rows if not (r.field_key == key and r.bbox and
                                r.bbox[1] <= (cell.box[1]+cell.box[3])/2 <= r.bbox[3] and
                                r.bbox[0] <= (cell.box[0]+cell.box[2])/2 <= r.bbox[2] and
                                r.review_status not in {"EDITED", "CONFIRMED"})]
                if not any(r.field_key in {"line.gross_weight", "line.volume"} for r in rows):
                    for n, detail in enumerate(measurements, 1):
                        for c in detail:
                            cells.append(BundleCell(c.key, c.text, c.box, c.confidence, n, c.unit, c.locale))
        if kind == "DELIVERY_ORDER" and re.search(r"(FCL|LCL)\s*/\s*(FCL|LCL)", text):
            rows = [r for r in rows if not (r.field_key == "transport.invoice_terms" and r.raw_value in {"FCL","LCL"})]
    if not cells and not groups:
        return rows
    existing = sorted({r.line_index for r in rows if r.line_index is not None})
    by_id = {r.raw_value: r.line_index for r in rows if r.line_index is not None and
             r.field_key in {"line.order_no", "line.container_no"}}
    indices = {}
    for cell in cells:
        if cell.key == "line.order_no" and cell.text in by_id:
            indices[cell.row] = by_id[cell.text]
    if len(existing) == 1 and {c.row for c in cells if c.row} == {1}:
        indices[1] = existing[0]
    for group in groups:
        identifier = group[0].text
        index = by_id.get(identifier)
        if index is None:
            index = max(existing, default=0) + 1
            existing.append(index)
        by_id[identifier] = index
        package = {c.key: c.text.casefold() for c in group}
        prior = {r.field_key: (r.raw_value or "").casefold() for r in rows if r.line_index == index}
        if ("line.package_count" in package and "line.package_unit" in package and
                prior.get("line.quantity") == package["line.package_count"] and
                prior.get("line.unit") == package["line.package_unit"]):
            rows = [r for r in rows if r.line_index != index or r.field_key not in {"line.quantity", "line.unit"}]
        for cell in group:
            cells.append(BundleCell(cell.key, cell.text, cell.box, cell.confidence, index, cell.unit, cell.locale))
    replacements = {}
    for cell in cells:
        index = indices.get(cell.row, cell.row)
        row = _from_cell(cell, page, kind, index)
        if index is not None:
            row.container_no = next((key for key, idx in by_id.items() if idx == index and re.fullmatch(r"[A-Z]{4}\d{7}", key or "")), None)
        replacements.setdefault((row.field_key, index), {})[row.raw_value] = row
    unique = {key: next(iter(values.values())) for key, values in replacements.items() if len(values) == 1}
    return [r for r in rows if (r.field_key, r.line_index) not in unique] + list(unique.values())


def reconcile_bill_totals(rows):
    """Suppress partial weights mapped as totals only with a complete, balanced container table."""
    from decimal import Decimal, InvalidOperation

    def number(r):
        try:
            value = Decimal(r.normalized_value or "")
            return value if value.is_finite() else None
        except InvalidOperation:
            return None

    lines = {}
    for r in rows:
        if r.line_index is not None and r.grounding_verified:
            lines.setdefault(r.line_index, {})[r.field_key] = r
    remove = set()
    for key, detail, unit, detail_unit in (
        ("transport.gross_weight_kg", "line.gross_weight", "transport.gross_weight_unit", "line.gross_weight_unit"),
        ("transport.volume_cbm", "line.volume", "transport.volume_unit", "line.volume_unit"),
    ):
        parts = [line for line in lines.values() if "line.container_no" in line]
        if len({line["line.container_no"].raw_value for line in parts}) != len(parts) or len(parts) < 2:
            continue
        if any(detail not in line or detail_unit not in line for line in parts):
            continue
        units = {"KG","KGS","KGM"} if detail == "line.gross_weight" else {"CBM","M3","M³"}
        if not all(line[detail_unit].raw_value.upper() in units for line in parts):
            continue
        values = [number(line[detail]) for line in parts]
        if any(v is None or v <= 0 for v in values):
            continue
        totals = [r for r in rows if r.field_key == key and r.line_index is None]
        if not any(r.grounding_verified and number(r) == sum(values) for r in totals):
            continue
        for row in totals:
            if number(row) in values and row.review_status not in {"CONFIRMED", "EDITED"}:
                remove.add(id(row))
                if not any(t.page == row.page and number(t) == sum(values) for t in totals):
                    remove.update(id(r) for r in rows if r.page == row.page and r.field_key == unit
                                  and r.review_status not in {"CONFIRMED", "EDITED"})
    return [r for r in rows if id(r) not in remove]
