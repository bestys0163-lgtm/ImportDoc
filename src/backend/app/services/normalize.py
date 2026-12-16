from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache

import pycountry

MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "SEPT": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}

CURRENCY_ALIASES = {
    "USD": "USD", "US$": "USD", "U.S.$": "USD", "U.S. DOLLARS": "USD", "US DOLLARS": "USD",
    "UNITED STATES DOLLAR": "USD", "美金": "USD", "美元": "USD",
    "VND": "VND", "VNĐ": "VND", "VIETNAM DONG": "VND", "人民币": "CNY", "CNY": "CNY", "RMB": "CNY",
    "元": "CNY", "EUR": "EUR", "EURO": "EUR", "欧元": "EUR", "HKD": "HKD", "港币": "HKD",
}

UNIT_ALIASES = {
    "CBM": "m³", "M3": "m³", "M³": "m³", "立方米": "m³",
    "KGS": "kg", "KG": "kg", "KILOGRAM": "kg", "KILOGRAMS": "kg", "公斤": "kg", "千克": "kg",
    "MT": "t", "TON": "t", "TONS": "t", "吨": "t",
    "PCS": "pcs", "PIECE": "pcs", "PIECES": "pcs", "件": "pcs",
    "PALLETS": "pallets", "PLT": "pallets", "托盘": "pallets",
    "CTNS": "cartons", "CARTONS": "cartons", "纸箱": "cartons",
    "CTN": "cartons", "CARTON": "cartons", "XCT": "cartons",
    "PCE": "pcs", "H87": "pcs", "PC": "pcs",
    "SET": "sets", "SETS": "sets", "BUNDLE": "bundles", "BUNDLES": "bundles",
    "PALLET": "pallets", "PKG": "packages", "PKGS": "packages", "PACKAGE": "packages",
    "KGM": "kg", "MTQ": "m³", "TNE": "t", "LBR": "lb", "LB": "lb", "LBS": "lb",
    "MBF": "MBF", "平方米": "m²",
}


def normalize_date(value: str | None) -> str | None:
    """Normalize common invoice date formats to ISO 8601 (YYYY-MM-DD).

    Returns None when the input is not a confidently parseable date; never guesses.
    """
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None

    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if m:
        y, mo, d = (int(g) for g in m.groups())
        return _iso(y, mo, d)

    m = re.fullmatch(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?", text)
    if m:
        y, mo, d = (int(g) for g in m.groups())
        return _iso(y, mo, d)

    m = re.fullmatch(r"([A-Za-z]{3,9})\.?,?\s*(\d{1,2})\s*,\s*(\d{4})", text)
    if m:
        mon = _month(m.group(1))
        if mon:
            return _iso(int(m.group(3)), mon, int(m.group(2)))

    m = re.fullmatch(r"(\d{1,2})[ /-]([A-Za-z]{3,9})[.,]?[ /-](\d{4})", text)
    if m:
        mon = _month(m.group(2))
        if mon:
            return _iso(int(m.group(3)), mon, int(m.group(1)))

    m = re.fullmatch(r"([A-Za-z]{3,9})\.?[ -](\d{1,2})[ -](\d{4})", text)
    if m:
        mon = _month(m.group(1))
        if mon:
            return _iso(int(m.group(3)), mon, int(m.group(2)))

    m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text)
    if m:
        a, b, y = (int(g) for g in m.groups())
        if a > 12:
            return _iso(y, b, a)
        if b > 12:
            return _iso(y, a, b)
        return _iso(y, b, a) if a == b else None
    return None


def _month(token: str) -> int | None:
    key = token.strip().upper().rstrip(".")
    if len(key) > 4:
        key = key[:4] if key[:4] in MONTHS else key[:3]
    return MONTHS.get(key)


def _iso(year: int, month: int, day: int) -> str | None:
    if not 1900 <= year <= 2200:
        return None
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _country_key(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.upper().replace("Đ", "D"))
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c))))


@lru_cache(maxsize=1)
def _country_index() -> dict[str, str]:
    # Names and alpha-2/alpha-3 come from the ISO data package. No fuzzy lookup.
    aliases = {
        "VIET NAM": "VN", "VIETNAM": "VN", "HOA KY": "US", "MY": "US", "U S A": "US",
        "TRUNG QUOC": "CN", "PR CHINA": "CN", "P R CHINA": "CN", "中国": "CN",
        "DAI LOAN": "TW", "TAIWAN": "TW", "NHAT BAN": "JP", "HAN QUOC": "KR",
        "HONG KONG SAR": "HK", "MACAU": "MO", "THAI LAN": "TH", "UK": "GB", "U K": "GB",
        "NGA": "RU", "DUC": "DE", "PHAP": "FR", "AN DO": "IN", "UC": "AU",
        "SOUTH KOREA": "KR", "NORTH KOREA": "KP", "LAOS": "LA",
    }
    index: dict[str, set[str]] = {}
    for country in pycountry.countries:
        for name in (country.alpha_2, country.alpha_3, country.name,
                     getattr(country, "official_name", ""), getattr(country, "common_name", "")):
            if name:
                index.setdefault(_country_key(name), set()).add(country.alpha_2)
    result = {key: next(iter(codes)) for key, codes in index.items() if len(codes) == 1}
    # Direct ISO identifiers take priority over localized abbreviations (MY, UC).
    return {**aliases, **result}


def normalize_country(value: str | None) -> str | None:
    return _country_index().get(_country_key(value)) if value else None


_TRADE_NUMBER = re.compile(
    r"^(?P<before>[A-Z]{3}|US\$|[€$£¥])?\s*(?P<number>[+-]?[0-9][0-9., \u00a0\u202f]*)"
    r"\s*(?P<after>[A-Z]{1,8}|M[³3]|[€$£¥])?$", re.I,
)


def _trade_token(value: str | None) -> tuple[str, str]:
    raw = unicodedata.normalize("NFKC", value or "").strip().replace("−", "-")
    negative = raw.startswith("(") and raw.endswith(")")
    match = _TRADE_NUMBER.fullmatch(raw[1:-1].strip() if negative else raw)
    if not match:
        return "", ""
    token = match["number"].strip()
    if " " in token:
        if not re.fullmatch(r"[+-]?\d{1,3}(?: \d{3})+(?:[.,]\d+)?", token):
            return "", ""
        token = token.replace(" ", "")
    if len(token) > 48 or (negative and token.startswith(("+", "-"))):
        return "", ""
    return ("-" + token if negative else token), match["after"] or ""


def _trade_readings(value: str | None) -> dict[str, Decimal]:
    token, _ = _trade_token(value)
    if not token:
        return {}
    readings = {}
    for grouping, decimal, locale in ((",", ".", "period_decimal"), (".", ",", "comma_decimal")):
        group, sep = re.escape(grouping), re.escape(decimal)
        if re.fullmatch(rf"[+-]?(?:[0-9]+|[0-9]{{1,3}}(?:{group}[0-9]{{3}})+)(?:{sep}[0-9]+)?", token):
            readings[locale] = Decimal(token.replace(grouping, "").replace(decimal, "."))
    return readings


def infer_trade_locale(values) -> str | None:
    decisive = {next(iter(parsed)) for value in values if len(parsed := _trade_readings(value)) == 1}
    return next(iter(decisive)) if len(decisive) == 1 else None


def parse_trade_decimal(value: str | None, locale: str | None = None) -> Decimal | None:
    readings = _trade_readings(value)
    unique = set(readings.values())
    return next(iter(unique)) if len(unique) == 1 else readings.get(locale)


# Strict Vietnamese thousands grouping with TWO or more dot groups
# ('607.301.890', '1.234.567'): a decimal separator appears at most once in any
# locale, so repeated groups are unambiguously grouping. A single trailing
# 3-digit group ('38.030', '1.180') stays hint-driven by design (see
# _resolve_locale), and irregular patterns ('1.2.3') stay unparseable.
_GROUPED = re.compile(r"[+-]?\d{1,3}(\.\d{3}){2,}")


def detect_number_locale(value: str | None) -> str:
    """Return 'comma_decimal' or 'period_decimal' based on separator placement."""
    if not value:
        return "period_decimal"
    text = str(value).strip()
    last_comma = text.rfind(",")
    last_dot = text.rfind(".")
    if last_comma == -1:
        # Two or more 3-digit dot groups are unambiguously thousands grouping
        # ('607.301.890' = 607301890), never a fraction, regardless of any
        # document-level hint.
        if _GROUPED.fullmatch(text):
            return "comma_decimal"
        return "period_decimal"
    if last_dot == -1:
        digits_after_comma = len(text) - last_comma - 1
        return "comma_decimal" if digits_after_comma != 3 else "period_decimal"
    return "comma_decimal" if last_comma > last_dot else "period_decimal"


def parse_decimal(value: str | None, locale: str | None = None) -> Decimal | None:
    """Parse a number string into Decimal without float rounding.

    Handles '41,686.84', '41.686,836', '26400.000', '38,03', '1 234,56'.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("\u00a0", "").replace(" ", "")
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    text = re.sub(r"[^\d,.+-]", "", text)
    if not text or not re.search(r"\d", text):
        return None
    loc = _resolve_locale(text, locale)
    if loc == "comma_decimal":
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        num = Decimal(text)
    except InvalidOperation:
        return None
    return -num if negative else num


def _resolve_locale(text: str, locale: str | None) -> str:
    """Prefer the string itself over a model hint whenever it is unambiguous.

    Both separators present (45,855.52 / 41.686,836) is decided by position. A trailing
    group of exactly three digits (26400.000, 1.180) is ambiguous to a reader but usually a
    thousands group or thousands-decimal notation, so the document-level hint wins there.
    """
    heuristic = detect_number_locale(text)
    has_comma, has_dot = "," in text, "." in text
    if has_comma and has_dot:
        return heuristic
    if not (has_comma or has_dot):
        return heuristic
    if not has_comma and _GROUPED.fullmatch(text):
        # Two or more dot groups cannot be a decimal point even in a
        # period-decimal document; the grouping read always wins over the hint.
        return "comma_decimal"
    if locale in {"comma_decimal", "period_decimal"}:
        return locale
    return heuristic


def quantize(value: Decimal | None, places: int) -> Decimal | None:
    if value is None:
        return None
    q = Decimal(1).scaleb(-places)
    return value.quantize(q)


def normalize_currency(value: str | None) -> str | None:
    if not value:
        return None
    key = str(value).strip().upper()
    return CURRENCY_ALIASES.get(key) or (key if pycountry.currencies.get(alpha_3=key) else None)


def normalize_unit(value: str | None) -> str | None:
    if not value:
        return None
    key = str(value).strip().upper().rstrip(".")
    return UNIT_ALIASES.get(key, str(value).strip())


def normalize_company(value: str | None) -> str | None:
    """Whitespace-only normalization.

    Company names are deliberately NOT merged or fuzzy-matched: requirement FR-04
    forbids collapsing two firms because their names look similar.
    """
    if not value:
        return None
    return re.sub(r"\s+", " ", str(value)).strip()


def normalize_volume_cbm(value: str | None) -> tuple[Decimal | None, str | None]:
    num = parse_decimal(value)
    return num, ("m³" if num is not None else None)


def number_to_str(value: Decimal | None) -> str | None:
    if value is None or not value.is_finite():
        return None
    raw = format(value, "f")
    return raw.rstrip("0").rstrip(".") if "." in raw else raw
