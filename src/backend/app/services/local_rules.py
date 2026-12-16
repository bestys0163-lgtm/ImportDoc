"""Read explicit headings and labelled values, keeping the printed spelling."""
from __future__ import annotations

import re
from collections import defaultdict

from .normalize import normalize_country, normalize_currency
from .section_details import HEADINGS


_TITLES = {title: kind for kind, titles in HEADINGS.items() for title in titles}
_TITLES.update({
    "PACKING SPECIFICATION": "PACKING_LIST",
    "PACKING LIST / WEIGHT LIST": "PACKING_LIST",
    "NON-NEGOTIABLE SEA WAYBILL": "TRANSPORT_DOCUMENT",
    "HOUSE BILL OF LADING": "TRANSPORT_DOCUMENT",
    "INSURANCE POLICY": "INSURANCE_POLICY",
    "CERTIFICATE OF INSURANCE": "INSURANCE_POLICY",
    "CERTIFICATE OF QUALITY": "QUALITY_CERTIFICATE",
    "GIẤY PHÉP NHẬP KHẨU": "IMPORT_LICENSE",
    "MATERIAL SAFETY DATA SHEET": "SAFETY_DATA_SHEET",
    "SAFETY DATA SHEET": "SAFETY_DATA_SHEET",
    "中华人民共和国海关出口货物报关单": "EXPORT_DECLARATION",
})


def classify_page(text: str) -> str | None:
    """Ambiguous headings are left to the model. A reference number is not a title."""
    lines = [" ".join(line.upper().split()).strip(" :|") for line in text.splitlines() if line.strip()]
    titles = set()
    for line in lines[:30]:
        if re.match(r"^TỜ KHAI (?:BỔ SUNG )?HÀNG (?:HÓA|HOÁ) NHẬP KHẨU\b", line):
            titles.add("CUSTOMS_DECLARATION_SCAN")
        title = re.sub(r"\s+\((?:ORIGINAL|COPY|B/L|A/N|D/O)\)$", "", line)
        if title in _TITLES:
            titles.add(_TITLES[title])
    if titles:
        return next(iter(titles)) if len(titles) == 1 else None
    header = "\n".join(lines[:45])
    if all(label in header for label in ("SỐ TỜ KHAI", "MÃ LOẠI HÌNH", "NGƯỜI NHẬP KHẨU", "SỐ VẬN ĐƠN")):
        return "CUSTOMS_DECLARATION_SCAN"
    return None


_NO = r"(?:NO\.?|NUMBER|#)"
_ID = r"(?=[A-Z0-9./_-]*\d)[A-Z0-9][A-Z0-9./_-]{0,59}"
_DATE = (r"(?:\d{1,4}[-./]\d{1,2}[-./]\d{2,4}|\d{1,2}[ -][A-Z]{3,9}\.?[ -]\d{2,4}"
         r"|[A-Z]{3,9}\.?[ -]\d{1,2},?[ -]?\d{4})")
_NUMBER = r"\d+(?:[.,]\d+)*"
_MONEY = r"(?:[A-Z]{3}|US\$)"
_WEIGHT = r"(?:KGS?|KGM|KILOGRAMS?|MTS?|TONS?|LBS?|TNE|LBR)"
_PACKAGE = r"(?:PKGS?|PACKAGES?|CTNS?|CARTONS?|PALLETS?|PLTS?|BUNDLES?|KIỆN)"
_VOLUME = r"(?:CBM|M3|M³|MTQ)"
_PLACE = r"[^\W\d_][\w .,'()/-]{0,79}"
_COMMERCIAL = {"COMMERCIAL_INVOICE", "SALES_CONTRACT_PO", "PACKING_LIST"}
_INVOICE_TOTAL = r"(?:TOTAL )?INVOICE (?:AMOUNT|VALUE|TOTAL)|TOTAL AMOUNT|TỔNG TRỊ GIÁ HÓA ĐƠN"

# Each pattern consumes a whole label/value pair. Never borrow a value from
# the next row or interpret an unlabelled table cell as a shipment total.
_RULES = (
    (rf"(?:COMMERCIAL )?INVOICE {_NO}|SỐ HÓA ĐƠN", _ID, "invoice_ref_no"),
    (r"INVOICE DATE|NGÀY HÓA ĐƠN", _DATE, "invoice_ref_date"),
    (rf"(?:(?:SALES?|PURCHASE) )?CONTRACT {_NO}|SỐ HỢP ĐỒNG", _ID, "contract_ref_no"),
    (rf"PACKING LIST {_NO}|P/L {_NO}", _ID, "packing_list_ref_no"),
    (rf"(?:P\.?O\.?|PURCHASE ORDER) {_NO}", _ID, "po_no"),
    (rf"(?:B/L|BL|BILL OF LADING|WAYBILL) {_NO}|SỐ VẬN ĐƠN", _ID, "waybill_no"),
    (rf"(?:MBL|M/B/L|MASTER B/L) {_NO}", _ID, "master_waybill_no"),
    (rf"(?:HBL|H/B/L|HOUSE B/L) {_NO}", _ID, "house_waybill_no"),
    (rf"BOOKING {_NO}", _ID, "booking_no"),
    (rf"(?:CONTAINER|CONT\.?|CNTR) {_NO}|SỐ CONTAINER", r"[A-Z]{4}\d{7}", "container_no"),
    (rf"SEAL {_NO}|SỐ SEAL", _ID, "seal_no"),
    (r"(?:TOTAL )?(?:NO\.|NUMBER) OF CONTAINERS|SỐ LƯỢNG CONTAINER", r"\d+", "container_count"),
    (r"ISSUE DATE|ISSUED DATE|DATE OF ISSUE|NGÀY PHÁT HÀNH", _DATE, "issue_date"),
    (r"ETA|ARRIVAL DATE|ESTIMATED ARRIVAL DATE|NGÀY HÀNG ĐẾN", _DATE, "arrival_date"),
    (r"(?:SHIPPED )?ON BOARD DATE", _DATE, "on_board_date"),
    (rf"(?:B/L )?VESSEL */ *VOY(?:AGE)?\.?(?: {_NO})?",
     r"(?P<vessel>[^\W\d_][\w .'-]{0,60}?)(?: */ *| )(?P<voyage>(?=[A-Z0-9]*\d)[A-Z0-9]{2,12}[A-Z])", None),
    (r"VESSEL(?: NAME)?|NAME OF VESSEL|TÊN TÀU", _PLACE, "vessel"),
    (rf"(?:VOYAGE|VOY\.?)(?: {_NO})?|SỐ CHUYẾN", _ID, "voyage"),
    (r"PORT OF LOADING|POL|CẢNG XẾP HÀNG", _PLACE, "loading_port"),
    (r"PORT OF DISCHARGE|POD|CẢNG DỠ HÀNG", _PLACE, "discharge_port"),
    (r"PORT OF DESTINATION", _PLACE, "destination_port"),
    (r"PLACE OF DELIVERY", _PLACE, "delivery_place"),
    (r"COUNTRY OF ORIGIN|ORIGIN|NƯỚC XUẤT XỨ", _PLACE, "origin_country_code"),
    (r"COUNTRY OF EXPORT|NƯỚC XUẤT KHẨU", _PLACE, "export_country_code"),
    (r"(?:INVOICE )?CURRENCY|ĐỒNG TIỀN HÓA ĐƠN", _MONEY, "currency"),
    (r"PAYMENT (?:METHOD|TERMS?)|PHƯƠNG THỨC THANH TOÁN", r"T/?T|TTR|L/?C|D/P|D/A", "payment_method"),
    (r"INCOTERMS?|PRICE TERMS?|DELIVERY TERMS?|TERMS OF DELIVERY|ĐIỀU KIỆN GIAO HÀNG",
     r"(?P<invoice_terms>EXW|FCA|FAS|FOB|CFR|CIF|CPT|CIP|DAP|DPU|DDP)(?: [\w .,()-]+)?", None),
    (r"(?:TOTAL )?GROSS (?:WEIGHT|WT\.?)|TỔNG TRỌNG LƯỢNG CẢ BÌ",
     rf"(?P<gross_weight>{_NUMBER})(?: *(?P<gross_weight_unit>{_WEIGHT}))?", None),
    (r"(?:TOTAL )?NET (?:WEIGHT|WT\.?)|TỔNG TRỌNG LƯỢNG TỊNH",
     rf"(?P<net_weight>{_NUMBER})(?: *(?P<net_weight_unit>{_WEIGHT}))?", None),
    (r"TOTAL (?:VOLUME|MEASUREMENT)|TỔNG THỂ TÍCH",
     rf"(?P<volume>{_NUMBER}) *(?P<volume_unit>CBM|M3|M³|MTQ)", None),
    (r"(?:TOTAL )?(?:NO\.? OF |NUMBER OF )?PACKAGES|TỔNG SỐ KIỆN",
     rf"(?P<packages>\d+)(?: *(?P<package_unit>{_PACKAGE}))?", None),
    (_INVOICE_TOTAL,
     rf"(?:(?P<currency>{_MONEY}) *)?(?P<total_amount>{_NUMBER})", None),
    (_INVOICE_TOTAL, rf"(?P<total_amount>{_NUMBER}) *(?P<currency>{_MONEY})", None),
)
_COMPILED = []
for label, value, key in _RULES:
    separator = r" *[:：] *" if value == _PLACE else r"(?: *[:：] *| +)"
    _COMPILED.append((re.compile(rf"(?:{label}){separator}({value})", re.I), key))
_OWN_NUMBER = {
    "COMMERCIAL_INVOICE": "invoice_ref_no",
    "SALES_CONTRACT_PO": "contract_ref_no",
    "PACKING_LIST": "packing_list_ref_no",
}
_COLUMNS = re.compile(
    r" *\| *|(?<=\d) (?=(?:INVOICE DATE|DATE) *:)"
    r"|(?<!/)(?<!ETA AT) (?=(?:PORT OF (?:LOADING|DISCHARGE|DESTINATION)|PLACE OF DELIVERY|POD|POL|VOYAGE(?: NO\.?)?) *:)", re.I,
)


def extract_labels(text: str, doc_type: str) -> dict[str, str]:
    """Return only unique, explicitly scoped values compatible with ExtractionOut."""
    seen = defaultdict(set)
    for line in text.splitlines():
        line = " ".join(line.split()).strip("| ").removeprefix("- ")
        vessel = re.search(r"(?:^|\| *)Vessel/Flight *\| *([A-Z][A-Z .'-]+?) +((?=[A-Z0-9]*\d)[A-Z0-9]{2,12}[A-Z])$", line, re.I)
        if vessel:
            seen["vessel"].add(vessel[1])
            seen["voyage"].add(vessel[2])
        for part in _COLUMNS.split(line):
            if doc_type in _COMMERCIAL:
                if number := re.fullmatch(rf"NO\.? *: *({_ID})", part, re.I):
                    seen["doc_number"].add(number[1])
                if date := re.fullmatch(rf"DATE *: *({_DATE})", part, re.I):
                    seen["issue_date"].add(date[1])
            for pattern, key in _COMPILED:
                if not (match := pattern.fullmatch(part)):
                    continue
                if key and key == _OWN_NUMBER.get(doc_type):
                    key = "doc_number"
                elif key == "invoice_ref_date" and doc_type == "COMMERCIAL_INVOICE":
                    key = "issue_date"
                if key:
                    seen[key].add(match[1])
                else:
                    for name, value in match.groupdict().items():
                        if value:
                            seen[name].add(value)
                break
    if doc_type in {"ARRIVAL_NOTICE", "TRANSPORT_DOCUMENT", "DELIVERY_ORDER"}:
        _shipping_blocks(text, seen, doc_type)
    result = {name: next(iter(values)) for name, values in seen.items() if len(values) == 1}
    for field, unit in (("gross_weight", "gross_weight_unit"), ("net_weight", "net_weight_unit"),
                        ("volume", "volume_unit"), ("packages", "package_unit")):
        if field not in result or len(seen[unit]) > 1:
            result.pop(field, None)
            result.pop(unit, None)
    for name in ("origin_country_code", "export_country_code"):
        if name in result and not normalize_country(result[name]):
            del result[name]
    if "currency" in result and not normalize_currency(result["currency"]):
        del result["currency"]
    if seen["currency"] and "currency" not in result:
        result.pop("total_amount", None)
    return result


def _shipping_blocks(text, seen, doc_type):
    """Read labelled transport fields with values underneath their headings."""
    original = [line for line in text.splitlines() if line.strip()]
    lines = [" ".join(line.replace("|", " ").split()) for line in original]
    for i, line in enumerate(lines):
        if bill := re.match(rf"^(?:B/L|BILL OF LADING) {_NO} *: *({_ID})(?: |$)", line, re.I):
            seen["waybill_no"].add(bill[1])
        following = lines[i + 1:i + 4]
        # Carriers may print the packaging unit and volume below the weight.
        total = re.fullmatch(rf"TOTAL *:? +(\d+) (?:({_PACKAGE}) )?({_NUMBER}) *({_WEIGHT})"
                             rf"(?: +({_NUMBER}) *({_VOLUME}))?", line, re.I)
        if total:
            count, unit, weight, weight_unit, volume, volume_unit = total.groups()
            if not unit and not volume and following:
                lower = re.fullmatch(rf"({_PACKAGE}) +({_NUMBER}) *({_VOLUME})", following[0], re.I)
                if lower:
                    unit, volume, volume_unit = lower.groups()
            if unit:
                seen["packages"].add(count)
                seen["package_unit"].add(unit)
                seen["gross_weight"].add(weight)
                seen["gross_weight_unit"].add(weight_unit)
                if volume:
                    seen["volume"].add(volume)
                    seen["volume_unit"].add(volume_unit)
        if not following:
            continue
        if re.search(r"\bBILL OF LADING NO\.? *:$", line, re.I):
            number = original[i + 1].split("|")[-1].strip()
            if re.fullmatch(_ID, number, re.I):
                seen["waybill_no"].add(number)
        if re.search(r"\bVESSE[L1]?\s*[/_]\s*VOY(?:AGE)?(?:/?FLAG)?\b", line, re.I):
            # Vessel and voyage share a cell, sometimes wrapped across two rows.
            candidates = following[:2]
            if "ARRIVING AT POD" in line.upper():
                candidates = [" ".join(row.split("|")[0].strip() for row in original[i+1:i+3])]
            for candidate in candidates:
                match = re.match(r"^([A-Z][A-Z .'-]{1,50}?) +((?=[A-Z0-9]*\d)[A-Z0-9]{2,12}[A-Z])\b",
                                 candidate, re.I)
                if match:
                    seen["vessel"].add(match[1])
                    seen["voyage"].add(match[2])
                    break
        if doc_type == "ARRIVAL_NOTICE" and re.search(r"\bETA AT POD\b", line, re.I):
            date = re.search(r"\bON:\s*(?:\w+day,\s*)?(\d{1,2} [a-z]{3,9},? \d{4})", " ".join(following), re.I)
            if date:
                seen["arrival_date"].add(date[1])
        if doc_type == "DELIVERY_ORDER":
            if re.search(r"DELIVERY ORDER \(PIN\)$", line, re.I) and re.fullmatch(_ID, following[0], re.I):
                seen["doc_number"].add(following[0])
            if re.search(r"\bDO ISSUE DATE\s*:$", line, re.I):
                date = re.search(rf"\b({_DATE})$", following[0], re.I)
                if date:
                    seen["issue_date"].add(date[1])
            if re.search(r"PORT OF DISCHARGE ETA$", line, re.I):
                date = re.search(rf"\b({_DATE})$", following[0], re.I)
                if date:
                    seen["arrival_date"].add(date[1])
