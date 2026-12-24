"""What one cell of a money row says: an amount, a currency, a date, a period, a code.

Shared by the blocks that keep rows of money and compare them, so that one figure is read in one way everywhere. A cell that
does not say one thing for certain is refused with the reason; nothing is guessed and nothing is rounded.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Any, Optional

from app.core.money_steps import exact, to_step

#: ISO 4217, the currencies in use, and ANG and BGN, which older books still carry.
CODES = frozenset("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD
CAD CDF CHF CLF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD
GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT
LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR
NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP
STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UYW UZS VED VES VND VUV WST XAF XCD
XCG XOF XPF YER ZAR ZMW ZWG
""".split())

#: No book holds more, and the sums stay exact below it.
TOO_LARGE = Decimal("1e18")
ORDERS = ("DMY", "MDY", "YMD")
_MONTHS = {name: at for at, name in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_CELL_ERRORS = frozenset("#DIV/0! #N/A #NAME? #NULL! #NUM! #REF! #VALUE! #SPILL! #CALC!".split())
#: Thousands never begin with a nought: 0,500 is a half written with a comma, not five hundred.
_NUMBER = re.compile(r"(?:[1-9][0-9]{0,2}(?:,[0-9]{2,3})*,[0-9]{3}|[0-9]+)(?:\.[0-9]*)?|\.[0-9]+")


def nothing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def text_of(value: Any, name: str = "value") -> str:
    """A code or a name as text. 4000 and 4000.0 of a sheet are the account 4000."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal, date)):
        raise ValueError(f"{name} must be a text or a number, not {type(value).__name__}")
    if isinstance(value, (datetime, date)):
        return _day(value)
    if isinstance(value, (float, Decimal)):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"{name} is not a number")
        return str(int(value)) if value == int(value) else format(Decimal(repr(value)) if isinstance(value, float) else value, "f")
    text = str(value).strip()
    if text.upper() in _CELL_ERRORS:
        raise ValueError(f"{name} holds the sheet's error {text}")
    return text


def _day(value: date) -> str:
    """The day; with the time of day where one is said."""
    if isinstance(value, datetime):
        return value.isoformat() if (value.hour, value.minute, value.second) != (0, 0, 0) else value.date().isoformat()
    return value.isoformat()


def currency_of(value: Any, name: str = "currency") -> str:
    code = text_of(value, name).upper()
    if code not in CODES:
        raise ValueError(f"{name} {code[:20]!r} is no currency code of ISO 4217")
    return code


def number_of(value: Any, name: str, decimal_sign: str = ".") -> Decimal:
    """An exact number as a ledger writes it: 1,234.50, (1,234.50), 1,234.50-, and with ``decimal_sign`` a comma 1.234,50."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError(f"{name} must be a number, not {type(value).__name__}")
    if isinstance(value, str):
        text = value.strip().replace("\u2212", "-").replace("\u00a0", " ").replace("\u202f", " ")
        minus = 0
        if text.startswith("(") and text.endswith(")"):
            text, minus = text[1:-1].strip(), minus + 1
        if text[:1] in ("-", "+"):
            text, minus = text[1:].strip(), minus + (text[0] == "-")
        if text.endswith("-"):
            text, minus = text[:-1].strip(), minus + 1
        if decimal_sign == ",":
            text = text.translate({ord(","): ".", ord("."): ","})
        text = re.sub(r"(?<=[0-9])[ '\u2019](?=[0-9]{3}(?:[^0-9]|$))", ",", text)
        if minus > 1 or not _NUMBER.fullmatch(text):
            raise ValueError(f"{name} {value.strip()[:40]!r} is no number written with {decimal_sign!r} for the decimals")
        found = Decimal(text.replace(",", "")) * (-1 if minus else 1)
    else:
        found = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    if not found.is_finite():
        raise ValueError(f"{name} is not a number")
    if abs(found) >= TOO_LARGE:
        raise ValueError(f"{name} {str(value)[:40]} is larger than any amount this can hold")
    return found


def amount_of(value: Any, currency: str, name: str = "amount", decimal_sign: str = ".", scale: Decimal = Decimal(1)) -> Decimal:
    """An amount in the decimals of its currency. A code beside the figure must be the currency's own; a finer amount is refused."""
    if isinstance(value, str):
        code = re.fullmatch(r"\s*([A-Za-z]{3})\s*(?=[-+(0-9.,\u2212])(.+)|(.*[0-9).,\-])\s*([A-Za-z]{3})\s*", value)
        if code:
            said = (code[1] or code[4]).upper()
            if said != currency:
                raise ValueError(f"{name} {value.strip()[:40]!r} says {said} and its row says {currency}")
            value = code[2] or code[3]
    found = number_of(value, name, decimal_sign) * scale
    if abs(found) >= TOO_LARGE:
        raise ValueError(f"{name} {str(value)[:40]} is larger than any amount this can hold")
    return plain(exact(found, currency, name))


def converted(amount: Decimal, rate: Decimal, into: str) -> Decimal:
    """The amount at the stated rate, rounded half up to the decimals of the other currency."""
    with localcontext() as sums:
        sums.prec = 80
        found = to_step(amount * rate, into)
    if abs(found) >= TOO_LARGE:
        raise ValueError("the converted amount is larger than any amount this can hold")
    return plain(found)


def plain(value: Decimal) -> Decimal:
    """Zero has no sign."""
    return abs(value) if value == 0 else value


def written(value: Decimal) -> str:
    return format(plain(value), "f")


def date_of(value: Any, name: str = "date", order: Optional[str] = None) -> str:
    """The day as YYYY-MM-DD. 03/04/2026 is two days, so figures alone are read only in the ``order`` that is said."""
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    text = text_of(value, name)
    iso = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[T ][0-9:.]+(?:Z|[+-][0-9:]+)?)?", text)
    parts = re.split(r"[/.\- ]+", text)
    try:
        if iso:
            return date.fromisoformat(iso[1]).isoformat()
        if len(parts) == 3 and parts[1][:3].lower() in _MONTHS and parts[1].isalpha() and re.fullmatch("[0-9]{4}", parts[2]):
            return date(int(parts[2]), _MONTHS[parts[1][:3].lower()], int(parts[0])).isoformat()
        if order and len(parts) == 3 and all(p.isdigit() for p in parts) and len(parts[order.index("Y")]) == 4:
            return date(*(int(parts[order.index(k)]) for k in "YMD")).isoformat()
    except ValueError:
        raise ValueError(f"{name} {text[:30]!r} is no day of the calendar") from None
    raise ValueError(f"{name} {text[:30]!r} is not written YYYY-MM-DD" + (f" nor in the order {order} with a year of four figures" if order
                     else "; say date_order (DMY, MDY or YMD) if its figures stand in another order"))


def period_of(value: Any, name: str = "period") -> str:
    """A month YYYY-MM, a quarter YYYY-Qn or a year YYYY. A day gives its month."""
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m")
    text = text_of(value, name).upper()
    if re.fullmatch(r"[0-9]{4}", text) or re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2]|Q[1-4])", text):
        return text
    if re.fullmatch(r"[0-9]{4}(0[1-9]|1[0-2])", text):
        return f"{text[:4]}-{text[4:]}"
    if re.fullmatch(r"[0-9]{4}Q[1-4]", text):
        return f"{text[:4]}-{text[4:]}"
    if re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return date_of(text, name)[:7]
    raise ValueError(f"{name} {text[:30]!r} is no month YYYY-MM, quarter YYYY-Q1 or year YYYY")
