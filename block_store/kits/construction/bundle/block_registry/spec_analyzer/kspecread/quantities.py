"""Read the quantities written in running text, each with its unit and the words beside it.

    read_quantities("Excavate 1,250.5 m³ of soil and fix 45 tonnes of rebar.")
    -> 1250.5 m3 (volume) beside "soil"; 45 t (mass) beside "rebar"

What it does: a figure followed by a unit it knows, a multiplier between
them ("2.5 million m3"), a range ("between 150 and 200 mm"), a tolerance
("100 ± 5 mm"), sides ("5 m x 3 m"), a count ("12 no. doors") and a figure
that stands behind its words ("fourteen (14) days"). A limit keeps its
direction ("do not place more than 50 m3" is at most 50 m3; wording.py), or
says that it is unsure. Each row keeps the text as written and the words before and
after it, so a reader can always check what the figure is of.

What it never does: work out a quantity the text does not state, add two
figures up, or say what a figure is of when the words leave it open (``item``
is then None and ``item_unsure`` True). A figure that can be read more than one
way ("1 250 m3", "12,5 m"), that is written in words ("two hundred m3") or as a
fraction, or that has letters behind it which are no unit known here ("1.5bn")
is listed as not read, with the reason. A figure without a unit ("12 doors",
"SAR 5,000") is listed apart and never booked as a quantity. The numbers of
clauses, drawings and dates are no figures and are not listed.

Standard library only. Figures are held as Decimal; ``number()`` gives the
plain JSON number of one.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from decimal import Decimal
from itertools import pairwise
from typing import Any, NamedTuple

from .wording import ANY_NOT, SAYS, direction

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
        "g": ("0.001", ("gram", "grams", "gramme", "grammes")),
        "t": ("1000", ("t", "tonne", "tonnes", "mt", "metric ton", "metric tons")),
        "lb": ("0.45359237", ("lb", "lbs", "pound", "pounds")),
        "ton": (None, ("ton", "tons")),
    }),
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
    "apparent power": ("kVA", {"kVA": ("1", ("kva",)), "MVA": ("1000", ("mva",))}),
    "energy": ("kWh", {"kWh": ("1", ("kwh",)), "MWh": ("1000", ("mwh",))}),
    "voltage": ("V", {"V": ("1", ("volt", "volts")), "kV": ("1000", ("kv",))}),
    "time": ("day", {
        "day": ("1", ("day", "days", "calendar day", "calendar days")),
        "week": ("7", ("week", "weeks", "wk", "wks", "calendar week", "calendar weeks")),
        "hour": (None, ("hour", "hours", "hrs", "hr")),
        "minute": (None, ("minute", "minutes")),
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
    "angle": ("degree", {"degree": ("1", ("degree", "degrees"))}),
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
_RATE_TOP = {"l": "l", "w": "W"}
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


_PLAIN = [w for w in _INDEX if "/" not in w and _INDEX[w][0] != "count"]
_COUNT = [w for w in _INDEX if _INDEX[w][0] == "count"]
_GAP = r"[ \t\u00a0\u202f]"
_PER = rf"(?:{_GAP}*/{_GAP}*|{_GAP}+per{_GAP}+)"
_END = r"(?![A-Za-z0-9²³^]|/[A-Za-z0-9])"
_RATE = rf"(?:{_ways(_PLAIN + list(_RATE_TOP))})(?:{_PER}(?:{_ways(_PLAIN + list(_UNDER))}))+"
_UNIT = rf"(?=[A-Za-z°%])(?:{_RATE}|{_ways(w for w in _INDEX if w not in _COUNT)}|{_ways(_COUNT)})"

# ── Figures ──────────────────────────────────────────────────────────────────
#: Glued to a letter, a hyphen, a slash, a point or a comma a digit is part of a
#: code or of another figure ("A-101", "3.2.4", "12,5"), never one's start.
_FREE = r"(?<![\dA-Za-z_\-/.,#^\u066b\u066c])(?<!\d['\u2019])"
_SIGN = r"(?:(?<![0-9A-Za-z.,)])[-+\u2212])?"
_NUM = r"(?:(?:(?![0\u0660])\d{1,3}(?:,\d{3}){1,6}(?!\d|,\d)|(?![0\u0660])\d{1,2}(?:,\d{2}){1,5},\d{3}(?!\d|,\d)|\d{1,3}(?:[\u00a0\u202f]\d{3}){1,6}(?!\d)|\d+)(?:\.\d+)?(?:[eE][-+]?\d{1,2}(?!\d))?|\.\d+)"
_HOLD = r"(?![\d]|[.,]\d|[\u00a0\u202f]\d{3}(?!\d))"
#: "2.5 million m3": the word belongs to the figure.
_TIMES = {"thousand": 10**3, "million": 10**6, "milliard": 10**9, "billion": 10**9, "trillion": 10**12,
          "lakh": 10**5, "lakhs": 10**5, "crore": 10**7, "crores": 10**7}
#: Marks inside a figure that are the point or the comma of other hands: the Arabic decimal and thousands signs, and the
#: apostrophe between thousands. One sign for one sign, so every place in the text stays where it is.
_MARKS = ((re.compile(r"(?<=\d)\u066b(?=\d)"), "."), (re.compile(r"(?<=\d)\u066c(?=\d)"), ","),
          (re.compile(r"(?<=\d)['\u2019](?=\d{3}(?!\d))"), ","))
#: No quantity of anything built is larger; a figure past it is a code, or a slip of the pen.
_LARGEST = Decimal(10) ** 18
#: Written so, each is a thousandth and is as often meant as a million.
_TWO_SIZES = ("mW", "mPa")
#: Beside a currency these are millions and trillions; a lone capital M in a sentence of small letters can be either.
_MONEY_LETTERS = ("M", "Mn", "mn", "T", "MT")
#: Where a line that has no end is cut: before a figure that no word ties to the one before it.
_CUT = re.compile(r"(?<=[A-Za-z\u0600-\u06ff]{3})(?<!between)(?<!from)(?<!and)(?<!than) (?=\d)", re.IGNORECASE)
#: ... or between two words that are no unit together.
_CUT_WORDS = re.compile(r"(?<=[^\W\d])(?<!square)(?<!cubic)(?<!linear)(?<!running)(?<!metric)(?<! of)(?<! the)(?<! per) (?=[^\W\d]{3})", re.IGNORECASE)
_TIE = rf"(?:{_GAP}{{0,3}}|-)"  # "3 m", "3m", "a 3-metre trench"


def _times(name: str) -> str:
    return rf"(?:{_GAP}{{0,3}}(?P<{name}>{'|'.join(sorted(_TIMES, key=len, reverse=True))})\b)?"


_FLAGS = re.IGNORECASE
_QTY = re.compile(rf"(?P<pm>(?:±|\+/-|\+/\u2212){_GAP}?)?{_FREE}(?P<num>{_SIGN}{_NUM}){_HOLD}{_times('t')}{_TIE}(?P<unit>{_UNIT}){_END}", _FLAGS)
_RANGE = re.compile(
    rf"(?:(?P<open>\b(?:between|from)){_GAP}+)?{_FREE}(?P<a>{_SIGN}{_NUM}){_HOLD}{_times('ta')}(?:{_TIE}(?P<ua>{_UNIT}))?"
    rf"{_GAP}*(?P<sep>[-\u2013\u2014]|\bto\b|\band\b){_GAP}*(?P<b>{_SIGN}{_NUM}){_HOLD}{_times('tb')}{_TIE}(?P<unit>{_UNIT}){_END}", _FLAGS)
_TOLERANCE = re.compile(
    rf"{_FREE}(?P<a>{_SIGN}{_NUM}){_HOLD}{_times('ta')}(?:{_TIE}(?P<ua>{_UNIT}))?{_GAP}*(?:±|\+/-|\+/\u2212){_GAP}*"
    rf"(?P<b>{_NUM}){_HOLD}{_times('tb')}{_TIE}(?P<unit>{_UNIT}){_END}", _FLAGS)
_LEN = _ways(w for w in _INDEX if _INDEX[w][0] == "length") + r"|'|\""
_SIDE = rf"{_NUM}{_HOLD}(?:{_TIE}(?:{_LEN})(?![A-WYZa-wyz0-9²³^]))?"
_CROSS = rf"{_GAP}*(?:[x×*]|\bby\b){_GAP}*"
_SIDES = re.compile(rf"{_FREE}(?P<all>{_SIDE}(?:{_CROSS}{_SIDE}){{1,2}})(?!{_CROSS}\d)(?![0-9A-Za-z²³^])", _FLAGS)
_ONE_SIDE = re.compile(rf"(?P<num>{_NUM}){_HOLD}(?:{_TIE}(?P<unit>{_LEN})(?![A-WYZa-wyz0-9²³^]))?", _FLAGS)
#: A figure with a unit that the patterns above did not take: written in a way that has two readings.
_LOOSE = re.compile(
    rf"{_FREE}(?P<fig>\d[\d.,/]{{0,20}}(?:{_GAP}\d[\d.,/]{{0,12}}){{0,4}}){_TIE}(?P<unit>{_UNIT}){_END}", _FLAGS)
_SPACED = re.compile(r"(?<![\d.,/])[1-9]\d{0,2}(?: \d{3})+$")
_BARE = re.compile(rf"{_FREE}(?P<num>{_SIGN}{_NUM}){_HOLD}(?![A-Za-z0-9²³]|-\d{{1,2}}-\d){_times('t')}", _FLAGS)

# ── Figures that are there and are not read ──────────────────────────────────
_ONES = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
         "eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_WORDS = {**{w: n for n, w in enumerate(_ONES, 1)}, **{w: n * 10 for n, w in enumerate(_TENS, 2)}, "hundred": 100,
          "thousand": 1000, "million": 10**6, "billion": 10**9}
_WORDED = (rf"(?:(?:an?{_GAP}+)?(?:half|{'|'.join(sorted(_WORDS, key=len, reverse=True))}|dozen)\b)"
           rf"(?:(?:{_GAP}+|-)(?:and{_GAP}+)?(?:{'|'.join(sorted(_WORDS, key=len, reverse=True))}|dozen|half)\b){{0,8}}")
_PLAIN_UNIT = rf"(?:{_RATE}|{_ways(w for w in _INDEX if w not in _COUNT)})"
#: "fourteen (14) days": the figure repeats its words.
_REPEATED = re.compile(rf"\b(?P<words>{_WORDED}){_GAP}*\({_GAP}*(?P<num>{_NUM}){_GAP}*\){_GAP}*(?P<unit>{_UNIT}){_END}", _FLAGS)
_IN_WORDS = re.compile(rf"\b(?P<fig>{_WORDED}){_GAP}+(?:an?{_GAP}+)?(?P<unit>{_PLAIN_UNIT}){_END}", _FLAGS)
_FRACTION = re.compile(rf"(?<![\w.,/])(?:\d+{_GAP}?)?[\u00bc-\u00be\u2150-\u215e](?:{_TIE}(?P<unit>{_UNIT}){_END})?", _FLAGS)
_GAPPED = re.compile(rf"{_FREE}[1-9]\d{{0,2}}(?: \d{{3}}){{1,6}}(?![\d.,]\d|\d)(?! \d{{3}}(?!\d))(?:[.,]\d+)?", _FLAGS)
_MARKED = re.compile(rf"{_FREE}\d+(?:[.,]\d+)+(?![\w.,/\-]*[\w/\-])", _FLAGS)
_GLUED = re.compile(rf"{_FREE}(?P<num>{_NUM})(?P<tail>[A-Za-z][\w²³/]*)", _FLAGS)
_MONEY_WORD = re.compile(rf"{_GAP}{{1,3}}(?:k|mn|mio|mln|mil|mrd|bn|tn)\b\.?", _FLAGS)
#: "Section 12 M", "clause 4 l": the letter can be a part of the number.
_REFERENCE = re.compile(r"\b(?:sections?|clauses?|articles?|tables?|figures?|fig|annex|appendix|chapters?|paragraphs?|pages?|sheets?|"
                        r"parts?|items?|notes?|schedules?)\.?\s+$", _FLAGS)

# ── The words beside a figure ────────────────────────────────────────────────
#: Words that join, not name: a phrase beside a figure ends at one. Grammar only.
_LINKS = frozenset((
    "a", "an", "the", "of", "and", "or", "to", "for", "in", "into", "at", "on", "onto", "with", "from", "by", "is",
    "are", "was", "were", "be", "been", "being", "shall", "should", "must", "will", "may", "can", "has", "have",
    "had", "per", "as", "that", "which", "who", "than", "then", "this", "these", "those", "it", "its", "their",
    "there", "where", "when", "while", "if", "but", "x", "not", "no", "only", "also", "each", "every", "both",
    "between", "about", "approximately", "approx", "around", "circa", "roughly", "some", "total", "minimum",
    "maximum", "min", "max", "over", "under", "above", "below", "using", "after", "before", "within", "during",
    "until", "nor", "neither", "never", "none", "through", "including", "excluding", "across", "along", "against", "beneath", "behind",
))
#: A phrase before a figure ends at one of these: what stands on its other side belongs elsewhere.
_JOINS = frozenset((
    "and", "or", "but", "then", "while", "plus",
))
#: A full stop after one of these ends no sentence.
_SHORT = frozenset((
    "no", "nos", "nr", "ea", "pcs", "max", "min", "approx", "dia", "diam", "sq", "cu", "ref", "fig", "incl", "excl",
    "thk", "wt", "ht", "vol", "etc", "e.g", "i.e", "cl", "sec",
))
_MEASURED = frozenset((
    "thick", "thickness", "long", "length", "wide", "width", "deep", "depth", "high", "height", "tall", "dia",
    "diameter", "diam", "round", "clear", "apart", "centres", "centers", "cc", "c/c",
))
#: A line that ends in one of these goes on in the next.
_GOES_ON = _LINKS | frozenset(("exceed", "exceeding", "least", "most", "less", "more", "to", "conform", "comply", "accordance",
                               "grade", "class", "type", "use", "never", "cannot", "do", "does"))
_HOLDS_A_FIGURE = re.compile(rf"\d|[\u00bc-\u00be\u2150-\u215e]|\b(?:{'|'.join(_WORDS)}|half|dozen)\b", _FLAGS)
_WORD = re.compile(r"[A-Za-zÀ-ÿ0-9][\w'’&/+.\-]*", re.UNICODE)
_NO_MORE = re.compile(r"\s+(?:more|less|later|longer|fewer|greater|other|further)\b", _FLAGS)
_MILLIONS = re.compile(r"(?:[$€£¥]|\b[A-Z]{3})\s*$")
_ORDINAL = re.compile(r"(?:st|nd|rd|th|s)$", _FLAGS)
_STOP_CHAR = re.compile(r"(?:(?<!\bdia)(?<!\bdiam)(?<!\bthk)(?<!\bapprox)\.|[;:!?])(?=\s|$)|[,()\[\]|=•]|\t|\n(?!\s*[a-z])")


class _Hit(NamedTuple):
    start: int
    end: int
    fields: dict[str, Any]


def number(value: Any) -> Any:
    """A Decimal as the plain number JSON carries: 120, 1250.5."""
    if not isinstance(value, Decimal):
        return value
    return int(value) if value == value.to_integral_value() else float(value)


def _figure(written: str) -> Decimal:
    return Decimal(re.sub(r"[,\u00a0\u202f]", "", written).replace("\u2212", "-"))


def _scaled(num: str, times: str | None) -> Decimal:
    return _figure(num) * _TIMES[times.lower()] if times else _figure(num)


def _worded(words: str) -> Decimal | None:
    """The number that words say; None when they say none ("half", "a dozen")."""
    total = part = 0
    for word in re.findall(r"[a-z]+", words.lower()):
        if word == "and":
            continue
        if word in ("a", "an"):
            part += 1
        elif word not in _WORDS:
            return None
        elif word == "hundred":
            part = (part or 1) * 100
        elif _WORDS[word] >= 1000:
            total, part = total + (part or 1) * _WORDS[word], 0
        else:
            part += _WORDS[word]
    return Decimal(total + part)


def unit_of(written: str) -> tuple[str, str, Decimal | None] | None:
    """(kind, unit, scale to the kind's base unit) of a unit as written; None when it is not known. The scale is None
    for a unit that no fixed factor converts."""
    key = _key(written)
    if key == "'":
        key = "ft"
    elif key == '"':
        key = "inch"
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
        kinds.append(known[0] if known else {"l": "volume", "W": "power"}.get(special or "", "time"))
    joined = "/".join(parts)
    if joined in _INDEX:
        return _INDEX[joined]
    return "/".join(kinds), "/".join(names), None


def _converted(value: Decimal, scale: Decimal | None) -> Decimal | None:
    return None if scale is None else value * scale


def _find(text: str) -> tuple[list[_Hit], list[dict[str, Any]]]:
    """Every quantity in order, and the figures that were not read with the reason."""
    hits: list[_Hit] = []
    unread: list[dict[str, Any]] = []
    taken = bytearray(len(text))
    small = bool(re.search(r"[a-z]{3}", text))  # a text of capitals writes a metre as M

    def free(start: int, end: int) -> bool:
        return taken.find(1, start, end) < 0

    def take(start: int, end: int, fields: dict[str, Any]) -> None:
        hits.append(_Hit(start, end, fields))
        taken[start:end] = b"\x01" * (end - start)

    def leave(start: int, end: int, why: str) -> None:
        unread.append({"raw": text[start:end], "reason": why, "at": (start, end)})
        taken[start:end] = b"\x01" * (end - start)

    # "fourteen (14) days"
    for m in _REPEATED.finditer(text):
        unit = unit_of(m.group("unit"))
        if unit is None:
            continue
        if _worded(m.group("words")) != _figure(m.group("num")):
            leave(m.start(), m.end(), "the words and the figure behind them do not say the same number")
        else:
            take(m.start(), m.end(), {"kind": unit[0], "value": _figure(m.group("num")), "unit": unit[1], "scale": unit[2]})

    # "1 250 m3": one figure with a gap between its thousands, or two figures. The text alone does not say.
    for m in _LOOSE.finditer(text):
        fig = m.group("fig")
        if re.fullmatch(_NUM, fig) or not free(m.start(), m.end()):
            continue
        gap = _SPACED.search(fig)
        if gap:  # "zone 4 1 250 m3": the figure is the last of the row
            leave(m.start() + gap.start(), m.end(), "a gap in the figure: it can be one figure or two")
            continue
        if "/" in fig:
            why = "the figure is written as a fraction or beside a slash"
        elif re.search(r",\d", fig) and not re.search(r" ", fig):
            why = "the comma does not group thousands: it can be a decimal comma"
        else:
            continue
        leave(m.start(), m.end(), why)
    for m in _FRACTION.finditer(text):
        if free(m.start(), m.end()):
            leave(m.start(), m.end(), "the figure is written as a fraction or beside a slash")

    for m in _SIDES.finditer(text):
        sides = [(_figure(s.group("num")), s.group("unit")) for s in _ONE_SIDE.finditer(m.group("all"))]
        if not sides[-1][1] or not free(m.start(), m.end()):
            continue
        units = [unit_of(u or sides[-1][1]) for _n, u in sides]
        fields: dict[str, Any] = {
            "kind": "dimension", "value": None, "unit": units[-1][1],
            "sides": [{"value": n, "unit": u[1]} for (n, _w), u in zip(sides, units)],
        }
        if all(w for _n, w in sides):
            product, same = Decimal(1), len({u[1] for u in units}) == 1
            for (n, _w), u in zip(sides, units):
                product *= n if same else n * u[2]
            power = {2: "2", 3: "3"}[len(sides)]
            fields["value"], fields["unit"] = product, (units[-1][1] if same else "m") + power
            fields["value_is"] = "area of the two sides" if len(sides) == 2 else "volume of the three sides"
        else:
            fields["unit_written_once"] = True
        take(m.start(), m.end(), fields)

    for pattern, tolerance in ((_TOLERANCE, True), (_RANGE, False)):
        for m in pattern.finditer(text):
            unit = unit_of(m.group("unit"))
            first = unit_of(m.group("ua")) if m.group("ua") else unit
            if unit is None or first is None or first[0] != unit[0] or not free(m.start(), m.end()):
                continue
            if not tolerance and m.group("sep").lower() == "and" and (m.group("open") or "").lower() != "between":
                continue  # "150 and 200 mm" is two values
            if bool(m.group("ta")) != bool(m.group("tb")):
                leave(m.start(), m.end(), "the word for thousands or millions stands beside one end only: it can be meant for both")
                continue
            a, b = _scaled(m.group("a"), m.group("ta")), _scaled(m.group("b"), m.group("tb"))
            if first[1] != unit[1]:
                if first[2] is None or unit[2] is None:
                    continue
                a = a * first[2] / unit[2]
            low, high = (a - b, a + b) if tolerance else (min(a, b), max(a, b))
            if not tolerance and a > b and m.group("sep") in "-\u2013\u2014":
                continue  # "2026-10 m": no range runs down over a hyphen
            fields = {"kind": unit[0], "value": a if tolerance else None, "unit": unit[1], "low": low, "high": high,
                      "scale": unit[2]}
            letters = m.group("unit")
            if (letters in _MONEY_LETTERS and _MILLIONS.search(text[max(0, m.start() - 8):m.start()])) or (letters == "M" and small):
                leave(m.start(), m.end(), "beside what may be a currency, or alone: it can be millions")
                continue
            if tolerance:
                fields["tolerance"] = b
            elif a > b:
                fields["high_written_first"] = True
            take(m.start(), m.end(), fields)

    for m in _QTY.finditer(text):
        unit = unit_of(m.group("unit"))
        if unit is None or not free(m.start(), m.end()):
            continue
        value, written = _scaled(m.group("num"), m.group("t")), m.group("unit")
        if written.lower() == "no" and _NO_MORE.match(text[m.end():]):
            continue  # "5 no more than"
        beside = _MILLIONS.search(text[max(0, m.start() - 8):m.start()])
        if beside and (written in _MONEY_LETTERS or not beside.group(0).strip().isalpha()):
            leave(m.start(), m.end(), "beside what may be a currency: it can be millions")
            continue
        if written == "M" and small:
            leave(m.start(), m.end(), "M can be metres or millions")
            continue
        if len(written) == 1 and _REFERENCE.search(text[max(0, m.start() - 16):m.start()]):
            leave(m.start(), m.end(), "it can be the number of a part of a document, with its letter")
            continue
        if unit[0] == "count" and value != value.to_integral_value():
            continue
        if written in _TWO_SIZES:
            leave(m.start(), m.end(), f"{written} is a thousandth of the unit, and is often written for a million of it")
            continue
        fields = {"kind": unit[0], "value": value, "unit": unit[1], "scale": unit[2]}
        if m.group("pm"):
            fields["plus_or_minus"] = True
        take(m.start(), m.end(), fields)

    # What is left and is a figure all the same is named, so that nothing goes missing in silence.
    for pattern, why in (
        (_IN_WORDS, "the figure is written in words"),
        (_GAPPED, "a gap in the figure: it can be one figure or more"),
        (_MARKED, "the points or commas in it can group thousands or stand before the decimals"),
        (_GLUED, "the letters behind the figure are no unit known here"),
    ):
        for m in pattern.finditer(text):
            if not free(m.start(), m.end()):
                continue
            if pattern is _MARKED and (re.fullmatch(_NUM, m.group(0)) or re.fullmatch(r"\d+(?:\.\d{1,2}){2,}|\d+\.\d+(?:\.\d+)+", m.group(0))
                                       and not re.fullmatch(r"\d{1,3}(?:\.\d{3})+", m.group(0))):
                continue  # a plain figure, or the number of a clause
            if pattern is _GLUED:
                tail = m.group("tail")
                money = _MILLIONS.search(text[max(0, m.start() - 8):m.start()])
                if _ORDINAL.fullmatch(tail) or (len(tail) == 1 and tail not in "kK" and not money):
                    continue  # "3rd", "grid 4B"
            leave(m.start(), m.end(), why)

    huge = {id(h) for h in hits if any(abs(v) > _LARGEST for v in _figures_in(h.fields))}
    for hit in [h for h in hits if id(h) in huge]:
        leave(hit.start, hit.end, "larger than any quantity")
    hits = [h for h in hits if id(h) not in huge]
    hits.sort(key=lambda h: h.start)
    unread.sort(key=lambda u: u["at"])
    return hits, unread


def _figures_in(fields: dict[str, Any]) -> list[Decimal]:
    sides = [s["value"] for s in fields.get("sides", ())]
    return [v for v in (*sides, *(fields.get(k) for k in ("value", "low", "high"))) if isinstance(v, Decimal)]


def _clip(words: str) -> str:
    return re.sub(r"\s+", " ", words).strip(" \t\n-–—•*:=,")


def _phrase_after(text: str) -> tuple[str, bool, str]:
    """(the name that follows, whether "of" joins it, what stopped it). ``text`` ends at the next figure."""
    joined = bool(re.match(r"\s+of\b", text, _FLAGS))
    stop = _STOP_CHAR.search(text)
    body = text[:stop.start()] if stop else text
    if joined:
        body = re.sub(r"^\s+of\b(?:\s+(?:the|a|an)\b)?", "", body, flags=_FLAGS)
    words, ended = [], "stop" if stop else "figure"
    for m in _WORD.finditer(body):
        if m.group(0).lower().rstrip(".") in _LINKS:
            ended = m.group(0).lower()
            break
        words.append(m.group(0))
    return _clip(" ".join(words)), joined, ended


def _phrase_before(text: str) -> tuple[str, bool]:
    """(the name before the figure, whether a colon, "=", "|" or "is" joins it). ``text`` starts at the last figure."""
    tied = bool(re.search(r"(?:[:=|\t]|\b(?:is|are|was|were|be|totals?|measures?)\b[^.;:,]*)\s*$", text, _FLAGS))
    body = re.sub(r"[\s:=|\-–—]+$", "", text)
    stops = list(_STOP_CHAR.finditer(body))
    body = body[stops[-1].end():] if stops else body
    words: list[str] = []
    for word in reversed(_WORD.findall(body)):
        if word.lower() in _JOINS:
            break
        if word.lower().rstrip(".") in _LINKS:
            if words:
                break
            continue
        words.insert(0, word)
    return _clip(" ".join(words)), tied


def _split_measure(phrase: str) -> tuple[str, str | None]:
    """"thick blinding concrete" -> ("blinding concrete", "thick")."""
    words = phrase.split()
    if words and words[0].lower().rstrip(".") in _MEASURED:
        return " ".join(words[1:]), words[0].lower().rstrip(".")
    return phrase, None


def sentences(text: str) -> list[tuple[int, str]]:
    """The sentences and lines of a text, each with where it starts. A line that goes on is one with the next: it starts in
    small letters, or the line before it ends in a word that joins ("shall not be", "less than") or a comma."""
    cuts = [0]
    for m in re.finditer(r"[.!?;](?=\s)|\n\s*", text):
        before, sign = text[max(0, m.start() - 24):m.start()], m.group(0)[0]
        if sign == ".":
            word = re.search(r"[A-Za-z.]+$", before[-12:])
            if word and word.group(0).lower() in _SHORT:
                continue
        elif sign == "\n":
            word = re.search(r"([A-Za-z']+|,)[ \t\r]*$", before)
            if re.match(r"[a-z]", text[m.end():m.end() + 1]):
                continue
            if word and (word.group(1) == "," or word.group(1).lower() in _GOES_ON) and "\n" not in m.group(0)[1:]:
                continue
        cuts.append(m.start() + 1)
    cuts.append(len(text))
    return [(start, text[start:end]) for start, end in pairwise(cuts) if text[start:end].strip()]


def _pieces(text: str) -> list[tuple[int, str]]:
    """The sentences that hold a figure. One without an end is cut at a comma or a word, never inside a figure or between
    a figure and its unit; where it has no such place it stays whole."""
    out: list[tuple[int, str]] = []
    for start, sentence in sentences(text):
        end = start + len(sentence)
        while end - start > 4000:
            limits = start + 2000, min(end, start + 6000)
            comma = text.find(", ", *limits)
            if comma < 0:
                gap = _CUT.search(text, *limits) or _CUT_WORDS.search(text, *limits)
                comma = gap.start() if gap else -1
            if comma < 0:
                break
            out.append((start, text[start:comma + 1]))
            start = comma + 1
        out.append((start, text[start:end]))
    return [(start, piece) for start, piece in out if _HOLDS_A_FIGURE.search(piece)]


def _said(text: str, start: int, left: str, right: str, negated: bool) -> tuple[dict[str, Any], str, int]:
    """``direction`` of the figure at ``start``; the words before it are those since the last figure (``left``), while a
    "not" is looked for in the whole sentence."""
    if not negated and not SAYS.search(left) and not SAYS.search(right[:4]):
        return {}, left, 0
    base = max(0, start - 400)
    said, rest, read = direction(text[base:start], right)
    begin = start - len(left)
    return said, text[begin:max(begin, base + len(rest))], read


def read_quantities(text: str) -> dict[str, Any]:
    """``{"quantities": [...], "not_read": [...], "figures_without_unit": [...]}`` of a text, in the order written.

    A quantity: ``value`` and ``unit`` (or ``low`` and ``high`` for a range), ``kind``, ``base_value`` in
    ``base_unit`` where a fixed factor gives it, ``raw`` as written, ``item`` (the words it is tied to; None, with
    ``item_unsure``, when the words leave it open; ``item_carried`` when it is the figure before it that names it),
    ``before`` and ``after`` (the words on each side), ``measure`` ("thick"), ``bound`` (at_least, at_most, more_than, less_than, about) or ``bound_unsure`` with ``bound_words``
    where a limit can be read both ways, ``negated`` for what shall not be ("no 20 mm bars"; ``negated_unsure`` where a
    "not" stands before it and may mean something else), ``per`` and ``context`` (its sentence). TypeError for a text that is no text, ValueError for one that holds nothing.
    """
    if not isinstance(text, str):
        raise TypeError(f"the text must be text, not {type(text).__name__}")
    if not text.strip():
        raise ValueError("the text is empty")
    out: dict[str, list[dict[str, Any]]] = {"quantities": [], "not_read": [], "figures_without_unit": []}
    for start, piece in _pieces(text):
        for name, rows in _read_piece(piece, start).items():
            out[name].extend(rows)
    return out


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, list) else number(value)


def _read_piece(text: str, offset: int) -> dict[str, list[dict[str, Any]]]:
    """One sentence, read whole. ``offset`` is where it starts in the text."""
    written = text
    text = text.replace("\r", " ").replace("\n", " ")
    for mark, sign in _MARKS:
        text = mark.sub(sign, text)
    hits, unread = _find(text)
    held = bytearray(len(text))
    for start, end in [(h.start, h.end) for h in hits] + [u["at"] for u in unread]:
        held[start:end] = b"\x01" * (end - start)
    bare = []
    for m in _BARE.finditer(text):
        if held.find(1, m.start(), m.end()) >= 0:
            continue
        short = None if m.group("t") else _MONEY_WORD.match(text, m.end())
        if short:
            unread.append({"at": (m.start(), short.end()), "reason": "the letters behind the figure can stand for thousands or millions"})
        elif not m.group("t") and re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", m.group("num")) and _MILLIONS.search(text[max(0, m.start() - 8):m.start()]):
            unread.append({"at": (m.start(), m.end()), "reason": "beside what may be a currency: the point can group thousands"})
        elif abs(_scaled(m.group("num"), m.group("t"))) > _LARGEST:
            unread.append({"at": (m.start(), m.end()), "reason": "larger than any quantity"})
        else:
            bare.append(m)
    unread.sort(key=lambda u: u["at"])
    edges = sorted([(h.start, h.end) for h in hits] + [(m.start(), m.end()) for m in bare] + [u["at"] for u in unread])
    starts, ends = [s for s, _e in edges], sorted(e for _s, e in edges)

    def around(start: int, end: int) -> tuple[str, str]:
        left, right = bisect_right(ends, start) - 1, bisect_left(starts, end)
        return text[ends[left] if left >= 0 else 0:start], text[end:starts[right] if right < len(starts) else len(text)]

    context = re.sub(r"\s+", " ", text[:1200]).strip()[:400]
    rows: list[dict[str, Any]] = []
    waiting: list[int] = []
    negated = bool(ANY_NOT.search(text))
    claimed = False  # whether the word between the last figure and this one was read for the last ("40 mm min 60 mm max")
    for hit in hits:
        fields = dict(hit.fields)
        scale = fields.pop("scale", None)
        left, right = around(hit.start, hit.end)
        said, before_it, read = _said(text, hit.start, left, right, negated)
        if claimed and re.match(r"\s*(?:min|max)", left, _FLAGS) and "bound" in said:
            # "40 mm min 60 mm max": the word in the middle was read for the figure before it
            own = direction("", right)
            said, read = own[0], own[2]
            if "bound" not in said:  # ... and this one has none of its own: it can belong to either
                word = re.match(r"\s*(\w+)", left).group(1)
                said = {"bound_unsure": True, "bound_words": word}
                rows[-1].pop("bound", None)
                rows[-1].update(said)
        claimed = read > 0
        after, joined, ended = _phrase_after(right[read:])
        before, tied = _phrase_before(before_it)
        after_name, measure = _split_measure(after)
        only_links = all(w.lower().rstrip(".") in _LINKS | _MEASURED for w in _WORD.findall(left))
        beyond = "" if before or only_links else _phrase_before(re.sub(r"[\s,(]+$", "", before_it))[0]
        row: dict[str, Any] = {**fields, "raw": written[hit.start:hit.end], "item": None,
                               "before": before or beyond, "after": after}
        meets_next = ended == "figure" and starts[-1] >= hit.end
        if joined and after_name:
            row["item"] = after_name
        elif not after and meets_next and (re.fullmatch(r"\s*(?:of(?:\s+the)?|x|×)\s*", right, _FLAGS)
                                           or (row["kind"] == "count" and not right.strip() and not tied)):
            waiting.append(len(rows))  # "850 sqm of 20 mm thick tiles", "1 no. 25 kVA generator": the next figure names it
        elif tied and before:
            row["item"] = before
        elif after_name and before and meets_next:
            row["item_unsure"] = True  # "Concrete 60 m3 Soil 120 m3": the words may belong to either side
        elif after_name:
            row["item"] = after_name
        elif before:
            row["item"] = before
        elif rows and rows[-1]["item"] and only_links:
            # "12 m long, 3 m wide": the same thing's next measure
            row["item"], row["item_carried"] = rows[-1]["item"], True
        if measure:
            row["measure"] = measure
        row.update(said)
        if ended == "per":
            per = re.search(rf"\bper{_GAP}+(?P<unit>{_UNIT}){_END}", right, _FLAGS)
            if per and unit_of(per.group("unit")):
                row["per"] = unit_of(per.group("unit"))[1]
        if scale is not None:
            row["base_unit"] = base_unit(row["kind"])
            if row["value"] is not None:
                row["base_value"] = _converted(row["value"], scale)
            if "low" in row:
                row["base_low"], row["base_high"] = _converted(row["low"], scale), _converted(row["high"], scale)
        row["context"], row["start"], row["end"] = context, offset + hit.start, offset + hit.end
        rows.append(row)
    for index in reversed(waiting):
        row, following = rows[index], rows[index + 1] if index + 1 < len(rows) else None
        row["item"] = following["item"] if following else None
    for row in rows:
        if row["item"] is None:
            row["item_unsure"] = True

    loose = []
    for m in bare:
        left, right = around(m.start(), m.end())
        said, before_it, read = _said(text, m.start(), left, right, negated)
        loose.append({"value": _scaled(m.group("num"), m.group("t")), "before": _phrase_before(left)[0],
                      "after": _phrase_after(right[read:])[0], **said, **({"raw": written[m.start():m.end()]} if m.group("t") else {})})
    return {
        "quantities": _plain(rows),
        "not_read": [{"raw": written[u["at"][0]:u["at"][1]], "reason": u["reason"], "context": context} for u in unread],
        "figures_without_unit": _plain(loose),
    }
