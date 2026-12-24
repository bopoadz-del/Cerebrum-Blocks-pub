"""The units a construction text writes, and what one is in its base unit.

    unit_of("Sq. M")      -> ("area", "m2", 1)
    unit_of("kg/m3")      -> ("mass/volume", "kg/m3", None)

A unit that no fixed factor converts (a ton, a gallon, a working day in hours) has no factor and is never converted.
Standard library only.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

# ── Units ────────────────────────────────────────────────────────────────────
# kind -> its base unit, then {unit: (how many base units in one, ways of writing it)}.
# A unit with None converts to nothing here: a ton and a gallon differ from
# country to country, and a working day needs the working hours.
_L, _A, _V = "0.3048", "0.09290304", "0.028316846592"
_UNITS: dict[str, tuple[str, dict[str, tuple[str | None, tuple[str, ...]]]]] = {
    "length": ("m", {
        "m": ("1", ("m", "metre", "metres", "meter", "meters", "linear metre", "linear metres", "linear meter",
                    "linear meters", "running metre", "running metres", "running meter", "running meters")),
        "mm": ("0.001", ("mm", "millimetre", "millimetres", "millimeter", "millimeters")),
        "micron": ("0.000001", ("micron", "microns", "µm", "μm")),
        "cm": ("0.01", ("cm", "centimetre", "centimetres", "centimeter", "centimeters")),
        "km": ("1000", ("km", "kilometre", "kilometres", "kilometer", "kilometers")),
        "in": ("0.0254", ("inch", "inches")),
        "ft": (_L, ("ft", "foot", "feet")),
        "yd": ("0.9144", ("yd", "yard", "yards")),
        "mi": ("1609.344", ("mile", "miles")),
    }),
    "area": ("m2", {
        "m2": ("1", ("m2", "sqm", "sq m", "sq.m", "sq. m", "square metre", "square metres", "square meter",
                     "square meters")),
        "mm2": ("0.000001", ("mm2", "sq mm", "sq.mm", "square millimetres", "square millimeters")),
        "cm2": ("0.0001", ("cm2", "sq cm", "square centimetres", "square centimeters")),
        "km2": ("1000000", ("km2", "sq km", "square kilometres", "square kilometers")),
        "ha": ("10000", ("ha", "hectare", "hectares")),
        "ft2": (_A, ("ft2", "sqft", "sq ft", "sq.ft", "sq. ft", "square foot", "square feet")),
        "yd2": ("0.83612736", ("yd2", "sq yd", "square yard", "square yards")),
        "acre": ("4046.8564224", ("acre", "acres")),
    }),
    "volume": ("m3", {
        "m3": ("1", ("m3", "cum", "cu m", "cu.m", "cu. m", "cbm", "cubic metre", "cubic metres", "cubic meter",
                     "cubic meters")),
        "l": ("0.001", ("litre", "litres", "liter", "liters")),
        "ft3": (_V, ("ft3", "cuft", "cu ft", "cu.ft", "cubic foot", "cubic feet")),
        "yd3": ("0.764554857984", ("yd3", "cuyd", "cu yd", "cubic yard", "cubic yards")),
        "gallon": (None, ("gallon", "gallons")),
    }),
    "mass": ("kg", {
        "kg": ("1", ("kg", "kgs", "kilogram", "kilograms", "kilogramme", "kilogrammes")),
        "mg": ("0.000001", ("mg", "milligram", "milligrams")),
        "g": ("0.001", ("gram", "grams", "gramme", "grammes")),
        "t": ("1000", ("t", "tonne", "tonnes", "mt", "metric ton", "metric tons")),
        "lb": ("0.45359237", ("lb", "lbs")),
        "ton": (None, ("ton", "tons")),
    }),
    # "5,000 pounds" is a weight or an amount of money: the sentence says which.
    "mass or money": ("pound", {"pound": (None, ("pound", "pounds"))}),
    "force": ("kN", {
        "kN": ("1", ("kn", "kilonewton", "kilonewtons")),
        "MN": ("1000", ("mn", "meganewton", "meganewtons")),
        "kip": ("4.4482216152605", ("kip", "kips")),
    }),
    "pressure": ("kPa", {
        "kPa": ("1", ("kpa", "kn/m2")),
        "Pa": ("0.001", ("pa", "n/m2")),
        "MPa": ("1000", ("mpa", "n/mm2", "mn/m2")),
        "GPa": ("1000000", ("gpa", "kn/mm2")),
        "bar": ("100", ("bar",)),
        "psi": ("6.894757293168361", ("psi",)),
        "ksi": ("6894.757293168361", ("ksi",)),
        "kg/cm2": ("98.0665", ("kg/cm2", "kgf/cm2")),
    }),
    "power": ("kW", {
        "kW": ("1", ("kw", "kilowatt", "kilowatts")),
        "W": ("0.001", ("watt", "watts")),
        "MW": ("1000", ("mw", "megawatt", "megawatts")),
    }),
    "moment": ("kNm", {"kNm": ("1", ("knm", "kn.m", "kn-m"))}),
    "apparent power": ("kVA", {"kVA": ("1", ("kva",)), "MVA": ("1000", ("mva",))}),
    "energy": ("kWh", {"kWh": ("1", ("kwh",)), "MWh": ("1000", ("mwh",))}),
    "frequency": ("Hz", {"Hz": ("1", ("hz",)), "kHz": ("1000", ("khz",)), "MHz": ("1000000", ("mhz",))}),
    "current": ("A", {"A": ("1", ("amp", "amps", "ampere", "amperes"))}),
    "sound": ("dB", {"dB": ("1", ("db", "db(a)", "dba"))}),
    "light": ("lux", {"lux": ("1", ("lux",))}),
    "speed of turning": ("rpm", {"rpm": ("1", ("rpm",))}),
    "share": ("ppm", {"ppm": ("1", ("ppm",))}),
    "voltage": ("V", {"V": ("1", ("volt", "volts")), "kV": ("1000", ("kv",))}),
    "time": ("day", {
        "day": ("1", ("day", "days", "calendar day", "calendar days")),
        "week": ("7", ("week", "weeks", "wk", "wks", "calendar week", "calendar weeks")),
        "hour": (None, ("hour", "hours", "hrs", "hr")),
        "minute": (None, ("minute", "minutes", "mins")),
        "second": (None, ("second", "seconds", "secs")),
    }),
    "working time": ("working day", {
        "working day": ("1", ("working day", "working days", "workday", "workdays")),
        "working week": (None, ("working week", "working weeks")),
    }),
    # A month has no fixed number of days, so months convert only to years.
    "calendar period": ("month", {
        "month": ("1", ("month", "months")),
        "year": ("12", ("year", "years", "yr", "yrs")),
    }),
    "labour": ("man-hour", {
        "man-hour": ("1", ("man-hour", "man-hours", "man hour", "man hours", "manhour", "manhours")),
        "man-day": (None, ("man-day", "man-days", "man day", "man days", "manday", "mandays")),
    }),
    "temperature": ("°C", {"°C": ("1", ("°c", "degc", "deg c", "degrees celsius")),
                           "°F": (None, ("°f", "degf", "deg f", "degrees fahrenheit"))}),
    "angle": ("degree", {"degree": ("1", ("degree", "degrees", "°"))}),
    "percent": ("%", {"%": ("1", ("%", "percent", "per cent"))}),
    "count": ("no.", {"no.": ("1", ("no.", "no", "nos.", "nos", "nr.", "nr", "ea.", "ea", "each", "pcs.", "pcs",
                                    "pc", "piece", "pieces"))}),
}

#: The way of writing -> (kind, unit, scale to the kind's base unit or None).
_INDEX: dict[str, tuple[str, str, Decimal | None]] = {
    way: (kind, unit, None if scale is None else Decimal(scale))
    for kind, (_base, table) in _UNITS.items()
    for unit, (scale, ways) in table.items()
    for way in ways
}
#: What stands under the line of a rate only ("m3/h", "l/s"): in a sentence these letters are no units.
_UNDER = {"h": "h", "hr": "h", "hour": "h", "hours": "h", "s": "s", "sec": "s", "second": "s", "d": "day", "min": "min",
          "minute": "min"}
_RATE_TOP = {"l": "l", "w": "W", "g": "g"}
#: One letter that is a unit only when it is written just so.
_EXACT = {"h": "hour", "l": "l", "L": "l", "W": "W", "V": "V", "g": "g", "s": "second"}
_SUPERSCRIPT = {"²": "2", "³": "3"}


def base_unit(kind: str) -> str | None:
    """The unit a kind's ``base_value`` is in; None for a rate."""
    return _UNITS[kind][0] if kind in _UNITS else None


def _key(written: str) -> str:
    out = written.lower().replace("^", "")
    for sup, digit in _SUPERSCRIPT.items():
        out = out.replace(sup, digit)
    return re.sub(r"[ \t\u00a0\u202f]+", " ", out).strip()


def _ways(names: Any) -> str:
    """A pattern of the ways of writing, longest first; "m3" is also "m³" and "m^3", a space may be any gap."""
    out = []
    for name in sorted(set(names), key=len, reverse=True):
        body = re.escape(name).replace(r"\ ", r"[ \t\u00a0\u202f]+")
        if name[-1] in "23" and name[-2:-1].isalpha():
            body = re.escape(name[:-1]) + r"\^?(?:" + name[-1] + "|" + {"2": "²", "3": "³"}[name[-1]] + ")"
        elif "/" in name:
            body = re.escape(name).replace("2", r"\^?(?:2|²)")
        out.append(body)
    return "|".join(out)


PLAIN = [w for w in _INDEX if "/" not in w and _INDEX[w][0] != "count"]
COUNT = [w for w in _INDEX if _INDEX[w][0] == "count"]
GAP = r"[ \t\u00a0\u202f]"
_PER = rf"(?:{GAP}*/{GAP}*|{GAP}+per{GAP}+)"
#: What must not follow a unit: "50 mm2x" is none. A stroke and a figure may: "40 mm/50 mm".
END = r"(?![A-Za-z0-9²³^]|/[A-Za-z])"
#: The same where the word behind a stroke is looked at after it: "25 kg/bag", "100 mm/SAR 5", "5 m/s2a".
END_OR_STROKE = r"(?![A-Za-z0-9²³^])"
_RATE = rf"(?:{_ways(PLAIN + list(_RATE_TOP))})(?:{_PER}(?:{_ways(PLAIN + list(_UNDER))}))+"
UNIT = rf"(?=[A-Za-z°%µμ])(?:{_RATE}|{_ways(w for w in _INDEX if w not in COUNT)}|{_ways(COUNT)}|(?-i:[hlLWVgs]))"
ONE_UNIT = _ways(PLAIN)


def number(value: Any) -> Any:
    """A Decimal as the plain number JSON carries: 120, 1250.5."""
    if not isinstance(value, Decimal):
        return value
    return int(value) if value == value.to_integral_value() else float(value)


def unit_of(written: str) -> tuple[str, str, Decimal | None] | None:
    """(kind, unit, scale to the kind's base unit) of a unit as written; None when it is not known. The scale is None
    for a unit that no fixed factor converts."""
    if written in _EXACT:
        unit = _EXACT[written]
        return next(row for row in _INDEX.values() if row[1] == unit)
    key = _key(written)
    if key in _INDEX:
        return _INDEX[key]
    parts = [p.strip() for p in re.split(r"/|\sper\s", key)]
    if len(parts) < 2 or not all(parts):
        return None
    names: list[str] = []
    kinds: list[str] = []
    for place, part in enumerate(parts):
        special = (_UNDER if place else _RATE_TOP).get(part)
        known = _INDEX.get(part)
        if known is None and special is None:
            return None
        names.append(special or known[1])
        kinds.append(known[0] if known else {"l": "volume", "W": "power", "g": "mass"}.get(special or "", "time"))
    joined = "/".join(parts)
    if joined in _INDEX:
        return _INDEX[joined]
    return "/".join(kinds), "/".join(names), None
