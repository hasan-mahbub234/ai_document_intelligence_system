"""Value normalization shared by extractors, validation and cross-verification."""

import math
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from dateutil import parser as dateparser

# ISO-4217 codes accepted by validation (common trading currencies; extend as needed)
ISO_CURRENCIES = {
    "AED", "ARS", "AUD", "BDT", "BGN", "BHD", "BRL", "CAD", "CHF", "CLP", "CNY", "COP", "CZK",
    "DKK", "EGP", "EUR", "GBP", "HKD", "HUF", "IDR", "ILS", "INR", "JPY", "KES", "KRW", "KWD",
    "LKR", "MAD", "MXN", "MYR", "NGN", "NOK", "NPR", "NZD", "OMR", "PEN", "PHP", "PKR", "PLN",
    "QAR", "RON", "RUB", "SAR", "SEK", "SGD", "THB", "TRY", "TWD", "UAH", "USD", "VND", "ZAR",
}

CURRENCY_SYMBOLS = {
    "€": "EUR", "£": "GBP", "¥": "JPY", "₹": "INR", "৳": "BDT", "₩": "KRW", "₺": "TRY",
    "₽": "RUB", "₱": "PHP", "₫": "VND", "zł": "PLN", "R$": "BRL", "A$": "AUD", "C$": "CAD",
    "S$": "SGD", "HK$": "HKD", "Tk": "BDT", "Rs": "INR", "$": "USD",
}

_AMOUNT_RE = re.compile(r"[-+]?\(?\d[\d.,'  ]*\d\)?|[-+]?\d")


def parse_amount(value) -> Decimal | None:
    """Parse '1,234.56', '1.234,56', '(1 234.50)', '$ 99', 1234.5 → Decimal. None if unparseable."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return Decimal(str(value)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    if isinstance(value, Decimal):
        return value.quantize(Decimal("0.01"), ROUND_HALF_UP)
    s = str(value).strip()
    if not s:
        return None
    m = _AMOUNT_RE.search(s)
    if not m:
        return None
    raw = m.group(0)
    negative = raw.startswith("-") or (raw.startswith("(") and raw.endswith(")")) or s.endswith("-")
    raw = raw.strip("+-()").replace(" ", "").replace(" ", "").replace("'", "")
    if "," in raw and "." in raw:
        # whichever separator comes last is the decimal separator
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        head, _, tail = raw.rpartition(",")
        # "1,234" (thousands) vs "12,50" (decimal comma)
        if len(tail) == 3 and raw.count(",") >= 1 and len(head.replace(",", "")) <= 3 * raw.count(","):
            raw = raw.replace(",", "")
        elif len(tail) in (1, 2):
            raw = head.replace(",", "") + "." + tail
        else:
            raw = raw.replace(",", "")
    elif raw.count(".") > 1:
        head, _, tail = raw.rpartition(".")
        raw = head.replace(".", "") + ("." + tail if len(tail) != 3 else tail)
    try:
        d = Decimal(raw)
    except InvalidOperation:
        return None
    if negative:
        d = -d
    return d.quantize(Decimal("0.01"), ROUND_HALF_UP)


def parse_date(value, dayfirst: bool | None = None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s or s.lower() in {"nan", "nat", "none", "null"}:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return date.fromisoformat(s)
        except ValueError:
            return None
    try:
        if dayfirst is None:
            # Unambiguous when the first number > 12; else default to day-first (international)
            m = re.match(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", s)
            dayfirst = True
            if m and int(m.group(2)) > 12:
                dayfirst = False
        return dateparser.parse(s, dayfirst=dayfirst, fuzzy=True).date()
    except (ValueError, OverflowError, TypeError):
        return None


def detect_currency(text: str | None) -> str | None:
    if not text:
        return None
    up = text.upper()
    for code in re.findall(r"\b([A-Z]{3})\b", up):
        if code in ISO_CURRENCIES:
            return code
    for sym, code in sorted(CURRENCY_SYMBOLS.items(), key=lambda kv: -len(kv[0])):
        if sym in text:
            return code
    return None


def normalize_currency(value: str | None) -> str | None:
    if not value:
        return None
    v = str(value).strip()
    if v.upper() in ISO_CURRENCIES:
        return v.upper()
    return detect_currency(v)


def normalize_invoice_number(value: str | None) -> str | None:
    if not value:
        return None
    s = re.sub(r"[^A-Za-z0-9]", "", str(value)).upper()
    s = s.lstrip("0") or s
    return s or None


_SUFFIXES = r"\b(ltd|limited|llc|inc|incorporated|corp|corporation|co|company|gmbh|plc|pvt|private|sa|bv|ag)\b\.?"


def normalize_name(value: str | None) -> str | None:
    if not value:
        return None
    s = str(value).lower()
    s = re.sub(_SUFFIXES, " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = " ".join(s.split())
    return s or None


CENT = Decimal("0.01")


def money(v) -> Decimal | None:
    """Exact 2-dp Decimal for storage/arithmetic. Floats go through str() so 0.1 stays 0.1, not 0.1000000000000000055."""
    if v is None or isinstance(v, bool):
        return None
    try:
        d = v if isinstance(v, Decimal) else Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite():
        return None
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


def to_float(d: Decimal | None) -> float | None:
    return float(d) if d is not None else None


def json_safe(o):
    """Recursively replace NaN/Infinity (invalid in JSONB) with None and stringify unknown objects."""
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else o
    if isinstance(o, dict):
        return {str(k): json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [json_safe(v) for v in o]
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if o is None or isinstance(o, (str, int, bool)):
        return o
    return str(o)
