"""Read printed facts without a model, using page/sheet layout and explicit labels."""
from __future__ import annotations

from collections import defaultdict
import re
import unicodedata

from openpyxl.utils import get_column_letter

from .fields import ALL_FIELD_SPECS, is_critical
from .local_rules import classify_page, extract_labels
from .normalize import infer_trade_locale
from .schemas import ExtractionOut, LineItemOut, PartyOut
from .source_layout import position_fields


def folded(value):
    value = unicodedata.normalize("NFD", value.upper().replace("đ", "D").replace("Đ", "D"))
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).split())


def identify(text):
    raw = text.replace("  |  ", "\n")
    title = folded("\n".join(raw.splitlines()[:56]))
    if re.search(r"\b(?:TO KHAI HANG HOA NHAP KHAU|SO TO KHAI.*MA LOAI HINH)\b", title):
        return "CUSTOMS_DECLARATION_SCAN"
    if "出口货物报关单" in title:
        return "EXPORT_DECLARATION"
    if "KIEM DICH THUC VAT" in title or "PHYTOSANITARY CERTIFICATE" in title:
        return "PHYTOSANITARY_CERTIFICATE"
    if "BANG KE GO NHAP KHAU" in title:
        return "OTHER"
    if re.search(r"\b(?:PORT TO PORT OR COMBINED TRANSPORT BILL OF LADING|BILL OF LADING NO\.?)\b", title) and (
            "SHIPPER" in title and ("CONSIGNEE" in title or "BOOKING NO" in title)):
        return "TRANSPORT_DOCUMENT"
    if any(re.fullmatch(r"SERVICE CONTRACT(?:\s+(?:NO\.?|NUMBER)\s*[:#-]?\s*\S+)?", folded(line))
           for line in raw.splitlines()[:12]):
        return "SERVICE_CONTRACT"
    if "发货明细" in title and ("材积" in title or "片数" in title):
        return "PACKING_LIST"
    if re.search(r"\(\s*m\s*[2²]\s*\)", title, re.I):
        from .veneer_image import looks_like_veneer
        if looks_like_veneer(raw):
            return "PACKING_LIST"
    if "PURCHASING ORDER" in title or "采购订单" in title:
        return "SALES_CONTRACT_PO"
    # Combined workbooks often contain the invoice, packing list and contract in order.
    for line in raw.splitlines()[:12]:
        if (name := folded(line)) in ("COMMERCIAL INVOICE", "PACKING LIST", "PURCHASING ORDER", "PURCHASE ORDER"):
            return {"COMMERCIAL INVOICE":"COMMERCIAL_INVOICE","PACKING LIST":"PACKING_LIST"}.get(name,"SALES_CONTRACT_PO")
    if "销售码单" in title or "装箱单" in title:
        return "PACKING_LIST"
    if "保险单" in title or "INSURANCE POLICY" in title or "OCEAN MARINE CARGO CLAUSES" in title:
        return "INSURANCE_POLICY"
    if "PRODUCTS CONSIGNED FROM" in title and ("ORIGIN" in title or "REFERENCE NO" in title):
        return "CERTIFICATE_OF_ORIGIN"
    if "VOYAGE" in title and re.search(r"\bB/L\s*NO",title) and "MEASUREMENT" in title and "CARRIER" in title:
        return "TRANSPORT_DOCUMENT"
    if "ARRIVAL NOTICE" in title or "THONG BAO HANG DEN" in title:
        return "ARRIVAL_NOTICE"
    if "LENH GIAO HANG" in title or "DELIVERY ORDER (PIN)" in title or "DO ISSUE DATE" in title:
        return "DELIVERY_ORDER"
    kind = classify_page(raw)
    if kind:
        return kind
    signatures = [
        ("CERTIFICATE_OF_ORIGIN", r"CERTIFICATE OF ORIGIN|GIAY CHUNG NHAN XUAT XU|原产地证"),
        ("PACKING_LIST", r"PACKING (?:& WEIGHT )?(?:LIST|SPECIFICATION)|PHIEU DONG GOI|装箱单|THICKNESS QUALITY ITEM BUNDLE"),
        ("COMMERCIAL_INVOICE", r"COMMERCIAL INVOICE(?! (?:NO|NUMBER))|HOA DON THUONG MAI|商业发票"),
        ("SALES_CONTRACT_PO", r"(?:PURCHASE|SALES?) CONTRACT|HOP DONG MUA BAN|销售合同|购销合同"),
        ("INSURANCE_POLICY", r"INSURANCE (?:POLICY|CERTIFICATE)|保险单"),
        ("TRANSPORT_DOCUMENT", r"(?:OCEAN |HOUSE |MASTER )?BILL OF LADING(?! (?:NO|NUMBER))|SEA WAYBILL|VAN DON DUONG BIEN"),
    ]
    for kind, pattern in signatures:
        if re.search(pattern, title):
            return kind
    whole = folded(raw)
    if (re.search(r"\b[A-Z]{3}U\d{7}\b", whole)
            and re.search(r"\b(?:FREIGHT PREPAID|FREIGHT COLLECT|SHIPPED ON BOARD|SHIPPER'S LOAD)\b", whole)):
        return "TRANSPORT_DOCUMENT"
    if (("CONSIGNEE" in title and re.search(r"SHIPPER|VESSEL|PORT OF LOADING", title) and "INVOICE" not in title)
            or ("B/L" in title and "VOYAGE" in title and "BUNDLES" in whole)):
        return "TRANSPORT_DOCUMENT"
    if "INVOICE" in title and ("UNIT PRICE" in whole or "INVOICE AMOUNT" in whole):
        return "COMMERCIAL_INVOICE"
    if ("GROSS WEIGHT" in whole and "NET WEIGHT" in whole and "QUANTITY" in whole):
        return "PACKING_LIST"
    return "OTHER"


def continuation(text, previous):
    t = folded(text)
    markers = {
        "PACKING_LIST": r"BUNDLE|PACKING|NET WEIGHT|CARTON|TOTAL",
        "TRANSPORT_DOCUMENT": r"\bB/L\b|VOYAGE|CARRIER|CONTAINER|BILL OF LADING",
        "COMMERCIAL_INVOICE": r"UNIT PRICE|INVOICE AMOUNT|QUANTITY",
        "PHYTOSANITARY_CERTIFICATE": r"VAO SO SO|KIEM DICH|PHYTOSANITARY",
        "CUSTOMS_DECLARATION_SCAN": r"TRI GIA HOA DON|MA SO HANG HOA|SO TO KHAI",
    }
    return previous if previous in markers and re.search(markers[previous], t) else "OTHER"


def identify_grid(grid):
    from .local_extract import grid_text
    from .specialized_forms import timber_sheets
    for sheet in grid["sheets"]:
        start = folded(grid_text({"sheets": [dict(sheet, rows=sheet["rows"][:45])]}))
        if sheet["name"].upper() == "TKN" or all(
                anchor in start for anchor in ("SO TO KHAI", "NGUOI NHAP KHAU", "SO VAN DON")):
            return "CUSTOMS_DECLARATION_SCAN"
    if timber_sheets(grid):
        return "OTHER"
    types = [identify(grid_text({"sheets": [s]})) for s in grid["sheets"]]
    return next((kind for kind in types if kind != "OTHER"), "OTHER")


_ROLES = {
    "SELLER": "SELLER", "THE SELLER": "SELLER", "SUPPLIER": "SELLER", "BEN BAN": "SELLER",
    "BUYER": "BUYER", "THE BUYER": "BUYER", "BILL TO": "BUYER", "SOLD TO": "BUYER",
    "BEN MUA": "BUYER", "BUYER NAME": "BUYER", "SHIPPER": "SHIPPER", "SHIPPER/EXPORTER": "SHIPPER",
    "CONSIGNEE": "CONSIGNEE", "NOTIFY PARTY": "NOTIFY", "EXPORTER": "EXPORTER", "IMPORTER": "IMPORTER",
    "NGUOI NHAP KHAU": "IMPORTER", "NGUOI XUAT KHAU": "EXPORTER", "NGUOI NHAN HANG": "CONSIGNEE",
    "NGUOI GUI (SHIPPER)": "SHIPPER", "NGUOI NHAN (CONSIGNEE)": "CONSIGNEE",
    "PARTY A (SELLER)": "SELLER", "PARTY B (BUYER)": "BUYER",
    "被保险人(INSURED)": "INSURED", "INSURED": "INSURED", "NOTIFY": "NOTIFY",
    "ORDER TO": "SELLER", "SHIP TO": "CONSIGNEE",
    "FOR ACCOUNT & RISK OF MESSRS": "BUYER", "BENEFICIARY": "BENEFICIARY",
    "TO CHUC, CA NHAN XUAT KHAU": "EXPORTER", "TO CHUC, CA NHAN NHAP KHAU": "IMPORTER",
    "买方": "BUYER", "卖方": "SELLER", "收货人": "CONSIGNEE", "发货人": "SHIPPER",
}
_LABEL = re.compile(r"^(?:\d+[.)]\s*)?(.{1,38}?)\s*[:：]\s*(.*)$")
_COMPANY = re.compile(r"\b(?:LLC|LTD|LIMITED|INC|CORP|GMBH|CO LTD|COMPANY|TNHH|CONG TY|JSC)\b|有限公司")
_CONTACT = re.compile(r"^(?:TEL|PHONE|MOBILE|FAX|EMAIL|E-MAIL|CONTACT|TAX ID|MST|DIA CHI|ADDRESS)\b")
_END = re.compile(r"^(?:SELLER|BUYER|NOTIFY|CONSIGNEE|SHIPPER|DESCRIPTION|QUANTITY|PAYMENT|PORT|VESSEL|"
                  r"INVOICE|COMMODITY|BANK|DATE|CURRENCY|HEREBY|DELIVERY|PRICE|TOTAL|PLACE|ETA|CONTAINER)\b")


def parties(text):
    lines = [" ".join(line.split()).strip("| ") for line in text.splitlines() if line.strip()]
    seen = set()
    for i, line in enumerate(lines):
        cells = [c.strip() for c in line.split("|") if c.strip(" :")]
        for j, cell in enumerate(cells):
            m = _LABEL.match(cell)
            label = m[1] if m else cell
            role = _ROLES.get(folded(label).strip(" :"))
            if not role or role in seen:
                continue
            name = m[2].strip() if m else ""
            inline = not name and j+1 < len(cells) and _COMPANY.search(folded(cells[j+1]))
            if inline:
                name = cells[j+1].lstrip(":： ")
            address = []
            if name and (split := re.match(r"^(.+?\b(?:LTD|LIMITED|LLC|INC)\.?)\s+(\d+\s+\S+.*)$", name, re.I)):
                name = split[1]
                address.append(split[2])
            extra = {}
            for other in lines[i+1:i+7]:
                columns = [s.strip() for s in other.split("|")]
                if len(cells) > 1 and not inline and j >= len(columns):
                    break
                value = columns[j] if j < len(columns) else ""
                if role in {"CONSIGNEE","NOTIFY","SHIPPER"} and name:
                    value = value.rstrip("*").strip()
                folded_value = folded(value)
                if _END.match(folded_value) or not value or value.startswith(("* ", "• ")):
                    break
                if folded_value.startswith("ADD:") and name:
                    address.append(value.split(":",1)[1].strip())
                    continue
                if _CONTACT.match(folded_value):
                    match = _LABEL.match(value)
                    if match:
                        field = {"TAX ID":"tax_code", "MST":"tax_code", "PHONE":"phone", "TEL":"phone",
                                 "ADDRESS":"address", "DIA CHI":"address"}.get(folded(match[1]))
                        if field and match[2]:
                            extra[field] = match[2].rstrip("*#")
                    continue
                if ":" in value or re.match(r"^\d+[.)]\s", value):
                    break
                if not name or (not _COMPANY.search(folded(name)) and not address and _COMPANY.search(folded_value)):
                    name = (name+" "+value).strip()
                elif not address and re.fullmatch(r"(?:CO[., ]*)?(?:LTD|INC|LLC|LIMITED)\.?\s*(?:\([A-Z ]+\))?", value, re.I):
                    name += " " + value
                elif len(address) < 3 and len(value) < 150 and (address or re.search(
                        r"\d|STREET|ROAD|WARD|QUARTER|CITY|DISTRICT|INDUSTRIAL|BUILDING|LAND PLOT|KHU PHO|^NVOCC FOR ", folded_value)):
                    address.append(value)
                else:
                    break
            if address:
                extra.setdefault("address", " ".join(address))
            if name and not name.startswith("(") and len(name) <= 180 and (
                    _COMPANY.search(folded(name)) or (m and m[2] and len(name)>2)):
                yield PartyOut(name=name.rstrip(","), role=role, **extra)
                seen.add(role)


def read_printed(source, kind, labels):
    text = source.text
    lines = [" ".join(l.replace("|", " ").split()) for l in text.splitlines()]
    result = ExtractionOut()
    result.parties = list(parties(text))
    for k, v in column_labels(source.text, kind).items():
        labels.setdefault(k,v)
    for k, v in extract_labels("\n".join(lines), kind).items():
        labels.setdefault(k, v)
    if kind in {"COMMERCIAL_INVOICE", "PACKING_LIST", "SALES_CONTRACT_PO","ARRIVAL_NOTICE","DELIVERY_ORDER"}:
        for line in lines[:3]:
            if _COMPANY.search(folded(line)) and len(line)<100 and ":" not in line and not _END.match(folded(line)):
                result.issuer.value = line
                break
    for index, line in enumerate(lines):
        if kind in {"COMMERCIAL_INVOICE", "SALES_CONTRACT_PO", "PACKING_LIST"} and index < 15:
            if m := re.fullmatch(r"DATE\s*:\s*(\d{1,2}\s+[A-Z]{3,9},?\s+\d{4})", line, re.I):
                labels["issue_date"] = m[1]
            if re.fullmatch(r"ORDER NO\.?\s+DATE",line,re.I) and index+1<len(lines):
                if m := re.search(r"\b([A-Z][A-Z0-9/-]*\d[A-Z0-9/-]*)\s+([A-Z]{3},\d{1,2},\d{4})$",lines[index+1],re.I):
                    labels.update(doc_number=m[1],issue_date=m[2])
        if kind in {"COMMERCIAL_INVOICE", "SALES_CONTRACT_PO"}:
            labels.update(summary_values(line))
        if m := re.fullmatch(r"(?:VESSEL NAME|VESSEL/VOYAGE NO\.?)\s*:\s*([A-Z][A-Z .'-]+?)\s+([A-Z0-9]*\d[A-Z0-9]*)",line,re.I):
            labels.update(vessel=m[1], voyage=m[2])
        if m := re.fullmatch(r"(?:CONTAINER|CONT\.?) NO\.?\s*:\s*((?:[A-Z]{4}\d{7}[ ,;/]*)+)",line,re.I):
            labels["container_no"] = ", ".join(re.findall(r"[A-Z]{4}\d{7}",m[1],re.I))
        if m := re.search(r"\bPAYMENT TERMS?\s*:\s*(T/T|L/C|D/P|D/A|TTR)\b",line,re.I):
            labels["payment_method"] = m[1]
        if m := re.fullmatch(r"(?:NO\.?|SỐ)\s*:\s*(\S*\d\S*)",line,re.I):
            labels.setdefault("doc_number", m[1])
        if m := re.fullmatch(r"\(NO\.?\s*:\s*([A-Z0-9./-]*\d[A-Z0-9./-]*)\)",line,re.I):
            labels.setdefault("doc_number", m[1])
        if m := re.fullmatch(r"SEAL/CONT NO\.?\s*:?\s*([A-Z]{3}U\d{7})/([A-Z0-9-]{5,18})",line,re.I):
            labels.update(container_no=m[1],seal_no=m[2])
        if m := re.fullmatch(r"VESSEL/VOYAGE NO\.?\s*:?\s*([A-Z][A-Z .'-]+?)\s+([A-Z0-9/-]*\d[A-Z0-9/-]*)",line,re.I):
            labels.update(vessel=m[1],voyage=m[2])
        if kind=="INSURANCE_POLICY":
            if m := re.search(r"\bPOLICY NO\.?:\s*([A-Z0-9/-]*\d[A-Z0-9/-]*)",line,re.I):
                labels.setdefault("doc_number",m[1])
            if m := re.fullmatch(r"([A-Z]{3}U\d{7})/([A-Z0-9-]+)\s+HS CODE\s*:?\s*\d+",line,re.I):
                labels.update(container_no=m[1],seal_no=m[2])
            if m := re.fullmatch(r"N/M\s+(\d+)\s+(PALLETS?|CTNS?|PACKAGES?)\s+.+\s+(USD|EUR|CNY)\s+([\d.,]+)",line,re.I):
                labels.update(packages=m[1],package_unit=m[2],insured_currency=m[3],insured_amount=m[4])
            if m := re.search(r"Per conveyance S\.S\.\s+(.+?)\s+(\w*\d\w*)$",line,re.I):
                labels.update(vessel=m[1],voyage=m[2])
    if kind in {"COMMERCIAL_INVOICE", "SALES_CONTRACT_PO", "PACKING_LIST"}:
        read_trade_lines(text, result, kind)
        if not result.line_items and "片数" in text and "平方米" in text and "包号" in text:
            read_veneer_list(text, result)
    if kind in {"TRANSPORT_DOCUMENT", "DELIVERY_ORDER", "ARRIVAL_NOTICE"}:
        read_carriage(text, labels, result)
    return result


def summary_values(line):
    m = re.fullmatch(r"total amount\s*:\s*(\d+)\s+(pallets?|ctns?|cartons?)\s*(?:\([^)]{1,50}\)\s*)?"
                     r"([\d.,]+)\s*(m2|m3|sqm|kg|pcs)\s+([\d.,]+)\s+(usd|eur|cny|vnd)", line, re.I)
    return dict(zip(("packages","package_unit","goods_quantity","goods_unit","total_amount","currency"),
                    m.groups())) if m else {}


def read_veneer_list(text, result):
    """Piece count, square metres and cubic metres are distinct printed columns."""
    has_volume = "立方米" in text
    for line in text.splitlines():
        m = re.fullmatch(r"(?:(\d+#)\s+)?(\d+(?:/\d+)?)\s+(\d+)\s+(\d+(?:\.\d+)?)\s+"
                         r"(\d+)\s+(\d+(?:\.\d+)?)" + (r"\s+(\d+(?:\.\d+)?)" if has_volume else "")
                         + r"\s+([A-Z]{1,4})", " ".join(line.replace("|"," ").split()))
        if not m:
            continue
        item = LineItemOut()
        if m[1]:
            item.bundle_no.value = m[1]
        item.spec.value = " ".join(m.group(2,3,4))
        item.bundle_pieces.value = m[5]
        item.quantity.value = m[6]
        item.unit.value = "平方米"
        if has_volume:
            item.volume.value, item.volume_unit.value = m[7], "立方米"
        result.line_items.append(item)


_SEA_LABELS = {
    "SO (NO.)": "doc_number", "SO LENH / DO NO": "doc_number",
    "NGAY PHAT HANH / ISSUED DATE": "issue_date",
    "TAU (VESSEL)": "vessel", "TAU / VESSEL": "vessel",
    "CHUYEN (VOY.)": "voyage", "CHUYEN / VOYAGE": "voyage", "VOY": "voyage",
    "NGAY DEN (ETA)": "arrival_date", "NGAY CAP / DATE OF ARRIVAL": "arrival_date",
    "VAN DON CHINH (M-B/L)": "master_waybill_no", "MBL NO": "master_waybill_no",
    "VAN DON PHU (H-B/L)": "house_waybill_no", "HBL NO": "house_waybill_no",
    "SO CONTAINER / CONTAINER NO": "container_no", "DEN CANG (TERMINAL)": "discharge_port",
    "NOI NHAN HANG": "delivery_place", "TU (FROM)": "loading_port",
}
_EQUIPMENT = re.compile(
    r"\b(?P<container_no>[A-Z]{3}U\d{7})\s*(?:/\s*)?(?:20|40|45)['´]?(?:GP|HC|HQ|DC|RF|OT)"
    r"(?:\s*/\s*|\s+(?:FCL/FCL|CFS/CFS)\s+)(?P<seal_no>[A-Z0-9-]{5,20})\b", re.I)


def read_carriage(text, labels, result):
    """Support bilingual fields and equipment lists without treating local fees as cargo."""
    found = defaultdict(set)
    equipment = {}
    cargo = False
    for line in text.splitlines():
        cells = [c.strip() for c in line.split("|") if c.strip()]
        for j, cell in enumerate(cells):
            name, _, value = cell.replace("：", ":").partition(":")
            key = _SEA_LABELS.get(heading(name))
            if not key:
                continue
            if not value and j+1 < len(cells) and ":" not in cells[j+1].lstrip(": "):
                value = cells[j+1].lstrip(": ")
            value = value.strip()
            if safe_value(key, value):
                found[key].add(value)
        if match := _EQUIPMENT.search(line):
            equipment.setdefault(match["container_no"], set()).add(match["seal_no"])
        if m := re.fullmatch(r"([A-Z]{3}U\d{7})\s+FCL\s+\d{2}[A-Z]{2}\s+\((\d+)\s+(\w+)\)"
                             r"\s+SEAL:\s*(\S+)\s+([\d.,]+)\s+([\d.,]+)", " ".join(cells), re.I):
            equipment.setdefault(m[1],set()).add(m[4])
            if re.search(r"KGS\(GROSS\)\s*\|\s*CBM", text, re.I):
                for key, value in zip(("packages","package_unit","gross_weight","volume"),m.group(2,3,5,6)):
                    found[key].add(value)
        if re.search(r"HBL No\.", line, re.I) and len(cells)==6 and re.search(
                r"Unit Of Measure\s*\|\s*Quantity\s*\|\s*Weight\s*\|\s*Volume", text, re.I):
            if re.fullmatch(r"PP|PLTS?|CTNS?|PALLETS?",cells[2],re.I) and cells[3].isdigit():
                found["package_unit"].add(cells[2])
                found["packages"].add(cells[3])
                if all(re.fullmatch(r"[\d.,]+",v) for v in cells[4:]):
                    found["volume"].add(cells[5])
        if re.search(r"WEIGHT/MEASUREMENT", line, re.I):
            cargo = True
        if re.search(r"FEE|FREIGHT|EXCHANGRATE|REMARKS|UNIT\s*PRICE", line, re.I):
            cargo = False
        if match := re.search(r"\b(\d[\d.,]*)\s*(KGS?|KGM)\s+(\d[\d.,]*)\s*(CBM)\b", line, re.I):
            for key, val in zip(("gross_weight", "gross_weight_unit", "volume", "volume_unit"), match.groups()):
                found[key].add(val)
        if cargo or match:
            for key, pattern in (
                ("gross_weight", r"(\d[\d.,]*)\s*(KGS?|KGM)\b"),
                ("volume", r"(\d[\d.,]*)\s*(CBM)\b"),
                ("packages", r"\b(\d+)\s*(PP|PLTS?|PALLETS?|CTNS?|CARTONS?|PACKAGES?)\b"),
            ):
                if m := re.search(pattern, line, re.I):
                    found[key].add(m[1])
                    found["package_unit" if key == "packages" else key+"_unit"].add(m[2])
    if len(equipment) == 1:
        container, seals = next(iter(equipment.items()))
        found["container_no"].add(container)
        found["seal_no"].update(seals)
    elif equipment:
        for container, seals in equipment.items():
            item = LineItemOut()
            item.container_no.value = container
            if len(seals) == 1:
                item.seal_no.value = next(iter(seals))
            result.line_items.append(item)
    for key, values in found.items():
        if len(values) == 1 and (key not in {"gross_weight","gross_weight_unit","volume","volume_unit",
                                             "packages","package_unit"} or len(equipment) == 1 or
                                  (not equipment and "container_no" in found and len(found["container_no"])==1)):
            labels.setdefault(key, next(iter(values)))


def read_trade_lines(text, result, kind):
    """Read printed item rows underneath a quantity/price or weight header."""
    packing = kind == "PACKING_LIST"
    lines = text.splitlines()
    number = re.compile(r"\d[\d.,]*")
    active = False
    for i, line in enumerate(lines):
        cells = [v.strip() for v in line.split("|") if v.strip()]
        if not cells:
            continue
        if not active:
            header = folded(" ".join(lines[max(0, i-3):i+1])).replace("|", " ")
            if not re.search(r"\b(?:Q['’]?TY|QUANTITY)\b", header) or "DESCRIPTION" not in header:
                continue
            if packing:
                if not (re.search(r"\bN\.?W\b|NET WEIGHT", header) and re.search(r"\bG\.?W\b|GROSS WEIGHT", header)):
                    continue
            elif not (re.search(r"UNIT\s*PRICE|U'PRICE", header) and "AMOUNT" in header):
                continue
            if i+1 < len(lines) and "|" in lines[i+1] and re.fullmatch(r"[()A-Z0-9 |]{3,50}", lines[i+1], re.I):
                header += " " + folded(lines[i+1])
            active = True
            units = set(re.findall(r"\b(?:PCS|KGS?|CTNS?|SETS?|M2|SQM|CBM|MBF|MTK)\b", header))
            if packing and "PCS" in units:
                units -= {"KG","KGS"}
            currency = set(re.findall(r"\b(?:USD|EUR|CNY|VND|JPY)\b", header))
            continue
        if any(heading(v) in {"TOTAL", "GRAND TOTAL", "TONG CONG"} for v in cells[:2]):
            if result.line_items and number.fullmatch(cells[-1]):
                if not packing:
                    result.total_amount.value = cells[-1]
                elif len(cells) == 5 and all(number.fullmatch(cells[j]) for j in (0, 3, 4)):
                    result.packages.value, result.net_weight.value, result.gross_weight.value = cells[0], *cells[-2:]
            break
        if len(cells) < 4:
            continue
        desc, qty, first, second = cells[-4:]
        if not re.search("[A-Za-zÀ-ỹ一-龥]", desc) or not number.fullmatch(qty):
            continue
        item = LineItemOut()
        if packing:
            if len(cells) != 5 or not number.fullmatch(cells[0]):
                continue
            item.package_count.value = cells[0]
            if number.fullmatch(first) and number.fullmatch(second):
                item.net_weight.value, item.gross_weight.value = first, second
            elif first.startswith("@") and second.startswith("@") and i+1 < len(lines):
                # Per-package rates are not the weights for the whole row.
                totals = [v.strip() for v in lines[i+1].split("|")]
                if len(totals) == 2 and all(number.fullmatch(x) for x in totals):
                    item.net_weight.value, item.gross_weight.value = totals
            else:
                continue
        elif number.fullmatch(first) and number.fullmatch(second):
            item.unit_price.value, item.amount.value = first, second
            if len(currency) == 1:
                result.currency.value = item.currency.value = next(iter(currency))
        else:
            continue
        item.description.value, item.quantity.value = desc, qty
        if len(units) == 1:
            item.unit.value = next(iter(units))
        result.line_items.append(item)


_HEADERS = {
    "DATE OF INVOICE":"invoice_ref_date", "INVOICE DATE":"invoice_ref_date", "NO.OF INVOICE":"invoice_ref_no",
    "INVOICE NO":"invoice_ref_no", "INVOICE NUMBER":"invoice_ref_no", "TERM OF PAYMENT":"payment_method",
    "PORT OF LOADING":"loading_port", "PLACE OF LOADING":"loading_port", "POL":"loading_port",
    "PORT OF DISCHARGE":"discharge_port", "POD":"discharge_port", "PLACE OF DELIVERY":"delivery_place",
    "FINAL DESTINATION":"destination_port", "PORT OF DESTINATION":"destination_port",
    "B/L NO":"waybill_no", "BILL OF LADING NO":"waybill_no", "WAY BILL NO":"waybill_no",
    "WAYBILL NO":"waybill_no", "PLACE OF RECEIPT":"receipt_place", "BOOKING NO":"booking_no",
    "VESSEL NAME":"vessel", "VOYAGE NO":"voyage", "COUNTRY OF ORIGIN":"origin_country_code",
    "ETA":"arrival_date", "ETA(D/M/Y)":"arrival_date", "SAILING ON BOARD":"on_board_date",
    "合同编号":"contract_ref_no", "合同号":"contract_ref_no", "发票号码":"invoice_ref_no",
    "提运单号":"waybill_no", "件数":"packages", "毛重(千克)":"gross_weight", "净重(千克)":"net_weight",
}


def heading(text):
    return folded(text).strip(" :：.").replace("’","'")


def own(key, kind):
    if kind=="COMMERCIAL_INVOICE":
        return {"invoice_ref_no":"doc_number","invoice_ref_date":"issue_date"}.get(key,key)
    if kind=="SALES_CONTRACT_PO" and key=="contract_ref_no":
        return "doc_number"
    return key


def safe_value(key, value):
    if not value or len(value)>130 or heading(value) in _HEADERS or heading(value) in _ROLES:
        return False
    if re.match(r"^(?:TYPE OF MOVEMENT|LOADING PIER|ORIGINALS TO BE|FREIGHT PAYABLE|DESCRIPTION OF GOODS|MARKS AND)", heading(value)):
        return False
    if key == "booking_no" and not re.fullmatch(r"[A-Za-z0-9./_-]+",value.strip(": ")):
        return False
    if key.endswith(("_port","_place")) and re.match(r"^(?:FINAL DESTINATION|PLACE OF|PORT OF|TERMINAL NAME)", heading(value)):
        return False
    if key.endswith(("_no","_date","number","weight","packages")):
        return bool(re.search(r"\d",value))
    return bool(re.search(r"\w",value))


def column_labels(text, kind):
    rows = [[s.strip() for s in line.split("|") if s.strip(" :")] for line in text.splitlines()]
    values = defaultdict(set)
    for i, row in enumerate(rows):
        below = rows[i+1] if i+1<len(rows) else []
        labels = [heading(x) for x in row]
        if labels[:2]==["VESSEL/VOYAGE","B/L NO"] and len(below)==4 and len(row)==3:
            if re.fullmatch(r"(?=\w*\d)\w{2,12}",below[1]):
                values["vessel"].add(below[0])
                values["voyage"].add(below[1])
                below = ["", *below[2:]]
        for j, label in enumerate(labels):
            key = _HEADERS.get(label)
            if label=="DATE" and kind in ("SALES_CONTRACT_PO","COMMERCIAL_INVOICE","PACKING_LIST"):
                key="issue_date"
            if not key:
                continue
            key=own(key,kind)
            if j+1<len(row) and labels[j+1] not in _HEADERS and safe_value(key,row[j+1]):
                values[key].add(row[j+1].lstrip(":： "))
            elif len(row)==len(below) and safe_value(key,below[j]):
                values[key].add(below[j])
    return {key:next(iter(v)) for key,v in values.items() if len(v)==1}


_COLUMNS = {
    "DESCRIPTION OF GOODS":"description", "GOODS DESCRIPTION":"description", "DESCRIPTION":"description",
    "PRODUCT DESCRIPTION":"description", "PRODUCT NAME":"name", "TEN HANG":"name","MO TA HANG HOA":"description",
    "ITEM NO":"sku","ITEM CODE":"sku","SKU":"sku","MA HANG":"sku","ORDER NUMBER":"order_no",
    "QUANTITY":"quantity", "QTY":"quantity", "Q'TY":"quantity", "SO LUONG":"quantity","QUANTITY/UNIT":"quantity",
    "UNIT":"unit","UOM":"unit","DON VI TINH":"unit","DVT":"unit","UNIT PRICE":"unit_price","UNIT/PRICE":"unit_price",
    "U.PRICE":"unit_price","GROSS -WEIHT":"gross_weight","MEASUREMENT":"volume",
    "PRICE":"unit_price","DON GIA":"unit_price","AMOUNT":"amount","TOTAL AMOUNT":"amount","THANH TIEN":"amount",
    "HS CODE":"hs_code","MA HS":"hs_code","ORIGIN":"origin_country_code","XUAT XU":"origin_country_code",
    "NET WEIGHT":"net_weight","GROSS WEIGHT":"gross_weight","PACKAGES":"package_count","CONTAINER NO":"container_no",
    "SEAL NO":"seal_no","CURRENCY":"currency","SPECIFICATION":"spec","规格":"spec","数量":"quantity","单价":"unit_price",
    "金额":"amount","品名":"description","商品名称":"description","单位":"unit","商品编号":"hs_code",
}
_NUMERIC={"quantity","unit_price","amount","net_weight","gross_weight","package_count","volume"}


def table_values(key, value):
    if key in _NUMERIC:
        match = re.fullmatch(r"(?:(USD|EUR|CNY|VND|JPY)\s*)?(\d[\d.,]*)(?:\s*([A-Za-z]{1,8}[²³23]?))?",value)
        if not match:
            return
        yield key,match[2]
        if key=="quantity" and match[3]:
            yield "unit",match[3]
        if key in ("amount","unit_price") and match[1]:
            yield "currency",match[1]
        if key in ("gross_weight","net_weight") and match[3]:
            yield key+"_unit",match[3]
    elif key!="hs_code" or re.fullmatch(r"\d{4}(?:[.]?\d{2}){1,4}",value):
        yield key,value


def spreadsheet_rows(grid, kind):
    """Keep original cell addresses even for repeated amounts, IDs and units."""
    from .extract import FIELD_TO_MODEL_ATTR, ExtractedRow, normalize_field_value
    from .specialized_forms import timber_sheets, timber_sheet_rows
    if sheets := timber_sheets(grid):
        return timber_sheet_rows(sheets)
    keys = {attr:key for key,attr in FIELD_TO_MODEL_ATTR.items()}
    out, row_no, used = [], 0, set()
    for sheet in grid["sheets"]:
        rows = [[str(v).strip() if v is not None else "" for v in row] for row in sheet["rows"]]
        selected = identify("\n".join(" ".join(x for x in r if x) for r in rows[:25]))
        if selected=="OTHER":
            selected = kind
        locale = infer_trade_locale([v for r in rows for v in r if re.fullmatch(r"\d[\d.,]*",v)])
        def emit(key,value,i,j,line=None):
            if not key or not value or (sheet["name"],i,j,key) in used:
                return
            used.add((sheet["name"],i,j,key))
            spec=ALL_FIELD_SPECS.get(key)
            norm,unit=normalize_field_value(spec,value,locale) if spec else (value,None)
            ref=f"{sheet['name']}!{get_column_letter(j+1)}{i+1}"
            out.append(ExtractedRow(key,value,norm,unit,None,None,ref,None,"CELL",norm is not None,
                       "UNREVIEWED" if norm else "NEEDS_REVIEW",is_critical(key),line_index=line,
                       source_row_index=i+1,section_type=selected,number_locale=locale,
                       evidence_state="FACT_VERIFIED" if norm else "EVIDENCE_LOCATED"))
        columns = {}
        for i,row in enumerate(rows):
            occupied = [(j,v) for j,v in enumerate(row) if v]
            if not occupied:
                continue
            title = heading(occupied[0][1])
            if title in {"COMMERCIAL INVOICE","PACKING LIST","SALES CONTRACT","PURCHASING ORDER"}:
                selected = identify(title)
                columns = {}
                continue
            headers = {j:_COLUMNS[heading(v)] for j,v in occupied if heading(v) in _COLUMNS}
            if len(headers)>=2 and _NUMERIC.intersection(headers.values()):
                columns = headers
                continue
            if columns and (title.startswith("TOTAL:") or title in {"TOTAL","GRAND TOTAL","TONG","TONG CONG","合计"}):
                for j,v in occupied:
                    target = {"amount":"totals.total_amount","quantity":"transport.goods_quantity",
                              "gross_weight":"transport.gross_weight_kg","net_weight":"transport.net_weight_kg",
                              "package_count":"transport.packages","volume":"transport.volume_cbm"}.get(columns.get(j))
                    if target and re.fullmatch(r"\d[\d.,]*",v):
                        emit(target,v,i,j)
                columns = {}
                continue
            if columns:
                cells = [(k,s,j) for j,v in occupied if j in columns for k,s in table_values(columns[j],v)]
                for key, value, pos in list(cells):
                    if key not in {"quantity","gross_weight","net_weight"}:
                        continue
                    following = next(((j,v) for j,v in occupied if j>pos), None)
                    if following and following[0] not in columns and re.fullmatch(
                            r"PCS|SETS?|KGS?|KGM|CBM|M[23²³]|SQM|MTK|MBF|CTNS?", following[1], re.I):
                        cells.append(("unit" if key=="quantity" else key+"_unit", following[1], following[0]))
                if any(k in _NUMERIC for k,v,j in cells) and len(cells)>=2:
                    row_no+=1
                    for key,value,j in cells:
                        emit("line."+key,value,i,j,row_no)
                    continue
            for z,(j,v) in enumerate(occupied):
                label=heading(v)
                if label in {"STAMP OR SIGNATURE", "SIGNED BY"}:
                    continue
                for part in v.splitlines():
                    for attr, value in summary_values(part.strip()).items():
                        emit(keys.get(attr),value,i,j)
                    match = _LABEL.match(part.strip())
                    if not match or not match[2]:
                        continue
                    name = heading(match[1])
                    if name=="COMPANY NAME" and heading(v.splitlines()[0])=="BENEFICIARY":
                        name="BENEFICIARY"
                    if name in _ROLES and _COMPANY.search(folded(match[2])):
                        emit("party."+_ROLES[name].lower(),match[2].strip(),i,j)
                m=_LABEL.match(v)
                if m and m[2] and heading(m[1]) in _ROLES:
                    emit("party."+_ROLES[heading(m[1])].lower(),m[2],i,j)
                for key,value in extract_labels(v,selected).items():
                    emit(keys.get(key),value,i,j)
                if label in {"NO","ORDER NO","DATE"} and selected in {"SALES_CONTRACT_PO","COMMERCIAL_INVOICE"}:
                    if z+1<len(occupied) and re.search(r"\d",occupied[z+1][1]):
                        x, val = occupied[z+1]
                        y = i
                    elif i+1<len(rows) and j<len(rows[i+1]) and re.search(r"\d",rows[i+1][j]):
                        x,y,val=j,i+1,rows[i+1][j]
                    else:
                        continue
                    if label=="DATE" and re.fullmatch(r"\d{5}(?:\.0)?",val):
                        continue
                    emit("document.issue_date" if label=="DATE" else "document.doc_number",val,y,x)
                    continue
                if label not in _HEADERS and label not in _ROLES:
                    continue
                key=own(_HEADERS.get(label,""),selected)
                right=occupied[z+1] if z+1<len(occupied) else None
                if right and heading(right[1]) not in _HEADERS and heading(right[1]) not in _ROLES and safe_value(key,right[1]):
                    y,x,val=i,*right
                elif i+1<len(rows) and j<len(rows[i+1]) and safe_value(key,rows[i+1][j]):
                    y,x,val=i+1,j,rows[i+1][j]
                else:
                    continue
                if label in _ROLES:
                    if _COMPANY.search(folded(val)):
                        emit("party."+_ROLES[label].lower(),val,y,x)
                else:
                    emit(keys.get(key),val,y,x)
    return out


def located_rows(rows, source, kind):
    from .local_extract import supported_rows
    rows = [r for r in rows if r.raw_value]
    position_fields(rows, source.words)
    accepted = supported_rows(rows, source, None)
    for r in accepted:
        if r.bbox and source.words:
            x0,y0,x1,y1 = r.bbox
            tokens = [w for w in source.words if x0<=w.x<=x1 and y0<=w.y<=y1]
            exact = " ".join(w.text for w in tokens).casefold() == r.raw_value.casefold()
            if exact and r.normalized_value and min((w.confidence for w in tokens if w.confidence is not None),default=1)>=.85:
                r.grounding_verified, r.review_status, r.evidence_state = True, "UNREVIEWED", "FACT_VERIFIED"
            if source.scan and r.critical and (not tokens or any(
                    w.confidence is not None and w.confidence < .85 for w in tokens)):
                r.grounding_verified = False
        if source.scan and r.field_key.endswith("waybill_no") and re.match(r"^[0O]{1,3}[A-Z]+\d", r.raw_value, re.I):
            # A source text match against the OCR itself cannot disambiguate O/0.
            r.grounding_verified = False
        if not r.normalized_value or not r.grounding_verified:
            r.grounding_verified, r.review_status = False, "NEEDS_REVIEW"
            r.evidence_state = "EVIDENCE_LOCATED" if r.bbox else None
    return accepted


def declaration_rows(path, pages, grid, indexes):
    from .local_extract import read_page
    from .declaration_compare_reader import _tkn_excel, _tkn_pdf
    scanned = set()
    if grid is not None:
        from .local_extract import grid_text
        from .excel_reader import exact_cell_locations, unique_cell_ref
        rows = _tkn_excel(grid)
        if not rows:
            locations = exact_cell_locations(grid)
            rows = _tkn_pdf([grid_text({"sheets": [s]}) for s in grid["sheets"]])
            for r in rows:
                r.cell_ref = unique_cell_ref(locations, r.raw_value)
                r.page, r.provenance_type = None, "CELL"
                if not r.cell_ref:
                    r.grounding_verified, r.review_status = False, "NEEDS_REVIEW"
    else:
        local = list(pages)
        for i, page in enumerate(local):
            if len(page.strip()) < 30:
                source = read_page(path, indexes[i] if indexes else i, page, True)
                local[i] = source.text.replace("  |  ", "   ")
                scanned.add(i+1)
        rows = _tkn_pdf(local)
    result = []
    for r in rows:
        if not r.raw_value or not r.raw_value.strip():
            continue
        if r.page in scanned:
            r.provenance_type, r.grounding_verified, r.review_status = "IMAGE", False, "NEEDS_REVIEW"
        if indexes and r.page:
            r.page = indexes[r.page-1]+1
        r.critical = is_critical(r.field_key)
        r.normalized_value = r.raw_value
        r.evidence_state = "FACT_VERIFIED" if r.grounding_verified else "EVIDENCE_LOCATED"
        result.append(r)
    return result
