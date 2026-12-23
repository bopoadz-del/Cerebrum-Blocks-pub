"""Read the quantities written in running text, each with its unit and the words beside it.

    read_quantities("Excavate 1,250.5 m³ of soil and fix 45 tonnes of rebar.")
    -> 1250.5 m3 (volume) beside "soil"; 45 t (mass) beside "rebar"

What it does: a figure followed by a unit it knows, a range ("between 150 and
200 mm"), a tolerance ("100 ± 5 mm"), sides ("5 m x 3 m") and a count
("12 no. doors"). Each row keeps the text as written and the words before and
after it, so a reader can always check what the figure is of.

What it never does: work out a quantity the text does not state, add two
figures up, or say what a figure is of when the words leave it open (``item``
is then None and ``item_unsure`` True). A figure that can be read more than one
way ("1 250 m3", "12,5 m") is listed as not read, with the reason. A figure
without a unit ("12 doors", "SAR 5,000") is listed apart and never booked as a
quantity. Numbers in words ("twelve doors") are not read.

Standard library only. Figures are held as Decimal; ``number()`` gives the
plain JSON number of one.
"""

from __future__ import annotations

import re
from decimal import Decimal
from itertools import pairwise
from typing import Any, NamedTuple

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
_UNIT = rf"(?:{_RATE}|{_ways(w for w in _INDEX if w not in _COUNT)}|{_ways(_COUNT)})"

# ── Figures ──────────────────────────────────────────────────────────────────
#: Glued to a letter, a hyphen, a slash, a point or a comma a digit is part of a
#: code or of another figure ("A-101", "3.2.4", "12,5"), never one's start.
_FREE = r"(?<![0-9A-Za-z_\-/.,#])"
_SIGN = r"(?:(?<![0-9A-Za-z.,)])[-+\u2212])?"
_NUM = r"(?:(?:\d{1,3}(?:,\d{3})+(?!\d|,\d)|\d{1,3}(?:[\u00a0\u202f]\d{3})+(?!\d)|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?|\.\d+)"
_HOLD = r"(?![\d]|[.,]\d)"
_TIE = rf"(?:{_GAP}{{0,3}}|-)"  # "3 m", "3m", "a 3-metre trench"

_FLAGS = re.IGNORECASE
_QTY = re.compile(rf"(?P<pm>(?:±|\+/-|\+/\u2212){_GAP}?)?{_FREE}(?P<num>{_SIGN}{_NUM}){_HOLD}{_TIE}(?P<unit>{_UNIT}){_END}", _FLAGS)
_RANGE = re.compile(
    rf"(?:(?P<open>\b(?:between|from)){_GAP}+)?{_FREE}(?P<a>{_SIGN}{_NUM}){_HOLD}(?:{_TIE}(?P<ua>{_UNIT}))?"
    rf"{_GAP}*(?P<sep>[-\u2013\u2014]|\bto\b|\band\b){_GAP}*(?P<b>{_SIGN}{_NUM}){_HOLD}{_TIE}(?P<unit>{_UNIT}){_END}", _FLAGS)
_TOLERANCE = re.compile(
    rf"{_FREE}(?P<a>{_SIGN}{_NUM}){_HOLD}(?:{_TIE}(?P<ua>{_UNIT}))?{_GAP}*(?:±|\+/-|\+/\u2212){_GAP}*"
    rf"(?P<b>{_NUM}){_HOLD}{_TIE}(?P<unit>{_UNIT}){_END}", _FLAGS)
_LEN = _ways(w for w in _INDEX if _INDEX[w][0] == "length") + r"|'|\""
_SIDE = rf"{_NUM}{_HOLD}(?:{_TIE}(?:{_LEN})(?![A-WYZa-wyz0-9²³^]))?"
_CROSS = rf"{_GAP}*(?:[x×*]|\bby\b){_GAP}*"
_SIDES = re.compile(rf"{_FREE}(?P<all>{_SIDE}(?:{_CROSS}{_SIDE}){{1,2}})(?!{_CROSS}\d)(?![0-9A-Za-z²³^])", _FLAGS)
_ONE_SIDE = re.compile(rf"(?P<num>{_NUM}){_HOLD}(?:{_TIE}(?P<unit>{_LEN})(?![A-WYZa-wyz0-9²³^]))?", _FLAGS)
#: A figure with a unit that the patterns above did not take: written in a way that has two readings.
_LOOSE = re.compile(
    rf"{_FREE}(?P<fig>\d[\d.,/]{{0,20}}(?:{_GAP}\d[\d.,/]{{0,12}}){{0,4}}){_TIE}(?P<unit>{_UNIT}){_END}", _FLAGS)
_SPACED = re.compile(rf"(?<![\d.,/])\d{{1,3}}(?: \d{{3}})*{_GAP}*$")
_BARE = re.compile(rf"{_FREE}(?P<num>{_SIGN}{_NUM}){_HOLD}(?![A-Za-z0-9²³]|-\d{{1,2}}-\d)", _FLAGS)

# ── The words beside a figure ────────────────────────────────────────────────
#: Words that join, not name: a phrase beside a figure ends at one. Grammar only.
_LINKS = frozenset((
    "a", "an", "the", "of", "and", "or", "to", "for", "in", "into", "at", "on", "onto", "with", "from", "by", "is",
    "are", "was", "were", "be", "been", "being", "shall", "should", "must", "will", "may", "can", "has", "have",
    "had", "per", "as", "that", "which", "who", "than", "then", "this", "these", "those", "it", "its", "their",
    "there", "where", "when", "while", "if", "but", "x", "not", "no", "only", "also", "each", "every", "both",
    "between", "about", "approximately", "approx", "around", "circa", "roughly", "some", "total", "minimum",
    "maximum", "min", "max", "over", "under", "above", "below", "using", "after", "before", "within", "during",
    "until", "through", "including", "excluding", "across", "along", "against", "beneath", "behind",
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
_BOUNDS = [
    (re.compile(p + r"[\s:=]*(?:of\s*)?$", _FLAGS), name) for p, name in (
        (r"\b(?:not|no|nor)\s+(?:be\s+)?less\s+than", "at_least"),
        (r"\b(?:not|no|nor)\s+(?:be\s+)?more\s+than", "at_most"), (r"\bat\s+least", "at_least"),
        (r"\bmin(?:imum|\.)?", "at_least"), (r"\bmore\s+than", "more_than"), (r"\bless\s+than", "less_than"),
        (r"\bat\s+most", "at_most"), (r"\bup\s+to", "at_most"), (r"\bmax(?:imum|\.)?", "at_most"),
        (r"\b(?:not|nor)\s+(?:to\s+)?exceed(?:ing)?", "at_most"),
        (r"(?:\b(?:about|approximately|approx\.?|circa|around|roughly)|~)", "about"))
]
_BOUND_AFTER = re.compile(r"^\s*(?:\(?\s*)(?P<w>min(?:imum|\.)?|max(?:imum|\.)?)(?![A-Za-z])", _FLAGS)
_WORD = re.compile(r"[A-Za-zÀ-ÿ0-9][\w'’&/+.\-]*", re.UNICODE)
_NO_MORE = re.compile(r"\s+(?:more|less|later|longer|fewer|greater|other|further)\b", _FLAGS)
_MILLIONS = re.compile(r"(?:[$€£¥]|\b[A-Z]{3})\s*$")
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

    def free(start: int, end: int) -> bool:
        return all(end <= h.start or start >= h.end for h in hits) and all(
            end <= u["at"][0] or start >= u["at"][1] for u in unread)

    # "1 250 m3": one figure with a gap between its thousands, or two figures. The text alone does not say.
    for m in _LOOSE.finditer(text):
        fig = m.group("fig")
        if re.fullmatch(_NUM, fig) or not free(m.start(), m.end()):
            continue
        if _SPACED.search(fig) and re.fullmatch(r"\d{1,3}(?: \d{3})+", fig):
            why = "a gap in the figure: it can be one figure or two"
        elif "/" in fig:
            why = "the figure is written as a fraction or beside a slash"
        elif re.search(r",\d", fig) and not re.search(r" ", fig):
            why = "the comma does not group thousands: it can be a decimal comma"
        else:
            continue
        unread.append({"raw": m.group(0), "reason": why, "at": (m.start(), m.end())})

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
        hits.append(_Hit(m.start(), m.end(), fields))

    for pattern, tolerance in ((_TOLERANCE, True), (_RANGE, False)):
        for m in pattern.finditer(text):
            unit = unit_of(m.group("unit"))
            first = unit_of(m.group("ua")) if m.group("ua") else unit
            if unit is None or first is None or first[0] != unit[0] or not free(m.start(), m.end()):
                continue
            if not tolerance and m.group("sep").lower() == "and" and (m.group("open") or "").lower() != "between":
                continue  # "150 and 200 mm" is two values
            a, b = _figure(m.group("a")), _figure(m.group("b"))
            if first[1] != unit[1]:
                if first[2] is None or unit[2] is None:
                    continue
                a = a * first[2] / unit[2]
            low, high = (a - b, a + b) if tolerance else (min(a, b), max(a, b))
            if not tolerance and a > b and m.group("sep") in "-\u2013\u2014":
                continue  # "2026-10 m": no range runs down over a hyphen
            fields = {"kind": unit[0], "value": a if tolerance else None, "unit": unit[1], "low": low, "high": high,
                      "scale": unit[2]}
            if tolerance:
                fields["tolerance"] = b
            elif a > b:
                fields["high_written_first"] = True
            hits.append(_Hit(m.start(), m.end(), fields))

    for m in _QTY.finditer(text):
        unit = unit_of(m.group("unit"))
        if unit is None or not free(m.start(), m.end()):
            continue
        value, written = _figure(m.group("num")), m.group("unit")
        if written.lower() == "no" and _NO_MORE.match(text[m.end():]):
            continue  # "5 no more than"
        beside = _MILLIONS.search(text[max(0, m.start() - 8):m.start()])
        if beside and (written in ("M", "Mn", "mn") or not beside.group(0).strip().isalpha()):
            why = "beside what may be a currency: it can be millions"
            unread.append({"raw": m.group(0), "reason": why, "at": (m.start(), m.end())})
            continue
        if unit[0] == "count" and value != value.to_integral_value():
            continue
        fields = {"kind": unit[0], "value": value, "unit": unit[1], "scale": unit[2]}
        if m.group("pm"):
            fields["plus_or_minus"] = True
        hits.append(_Hit(m.start(), m.end(), fields))

    hits.sort(key=lambda h: h.start)
    return hits, unread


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


def _bound(before: str, after: str) -> tuple[str | None, str]:
    """(what the words say of the figure: "at_least", "at_most", "about" ..., the words before it without them)."""
    for pattern, name in _BOUNDS:
        m = pattern.search(before)
        if m:
            return name, before[:m.start()]
    m = _BOUND_AFTER.match(after)
    if m is None:
        return None, before
    return ("at_least" if m.group("w").lower().startswith("min") else "at_most"), before


def _pieces(text: str) -> list[tuple[int, str]]:
    """The sentences and lines of a text, each with where it starts. A line that goes on in small letters is one."""
    cuts = [0]
    for m in re.finditer(r"[.!?;](?=\s)|\n(?!\s*[a-z])", text):
        if m.group(0) == ".":
            word = re.search(r"[A-Za-z.]+$", text[max(0, m.start() - 12):m.start()])
            if word and word.group(0).lower() in _SHORT:
                continue
        cuts.append(m.end())
    cuts.append(len(text))
    out: list[tuple[int, str]] = []
    for start, end in pairwise(cuts):
        while end - start > 4000:  # one line without an end: cut it at a comma, which never parts a figure and its unit
            comma = text.find(", ", start + 2000, end)
            if comma < 0:
                break
            out.append((start, text[start:comma + 1]))
            start = comma + 1
        out.append((start, text[start:end]))
    return [(start, piece) for start, piece in out if re.search(r"\d", piece)]


def read_quantities(text: str) -> dict[str, Any]:
    """``{"quantities": [...], "not_read": [...], "figures_without_unit": [...]}`` of a text, in the order written.

    A quantity: ``value`` and ``unit`` (or ``low`` and ``high`` for a range), ``kind``, ``base_value`` in
    ``base_unit`` where a fixed factor gives it, ``raw`` as written, ``item`` (the words it is tied to; None, with
    ``item_unsure``, when the words leave it open; ``item_carried`` when it is the figure before it that names it),
    ``before`` and ``after`` (the words on each side), ``measure`` ("thick"), ``bound`` ("at_least"), ``per`` and
    ``context`` (its sentence). TypeError for a text that is no text, ValueError for one that holds nothing.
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
    hits, unread = _find(text)
    bare = [m for m in _BARE.finditer(text)
            if all(m.end() <= h.start or m.start() >= h.end for h in hits)
            and all(m.end() <= u["at"][0] or m.start() >= u["at"][1] for u in unread)]
    edges = sorted([(h.start, h.end) for h in hits] + [(m.start(), m.end()) for m in bare] + [u["at"] for u in unread])

    def around(start: int, end: int) -> tuple[str, str]:
        left = max((e for _s, e in edges if e <= start), default=0)
        right = min((s for s, _e in edges if s >= end), default=len(text))
        return text[left:start], text[end:right]

    context = re.sub(r"\s+", " ", text).strip()[:400]
    rows: list[dict[str, Any]] = []
    waiting: list[int] = []
    for hit in hits:
        fields = dict(hit.fields)
        scale = fields.pop("scale", None)
        left, right = around(hit.start, hit.end)
        bound, before_it = _bound(left, right)
        after, joined, ended = _phrase_after(_BOUND_AFTER.sub("", right, count=1))
        before, tied = _phrase_before(before_it)
        after_name, measure = _split_measure(after)
        only_links = all(w.lower().rstrip(".") in _LINKS | _MEASURED for w in _WORD.findall(left))
        beyond = "" if before or only_links else _phrase_before(re.sub(r"[\s,(]+$", "", before_it))[0]
        row: dict[str, Any] = {**fields, "raw": text[hit.start:hit.end], "item": None,
                               "before": before or beyond, "after": after}
        meets_next = ended == "figure" and any(s >= hit.end for s, _e in edges)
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
        if bound:
            row["bound"] = bound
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
        loose.append({"value": _figure(m.group("num")), "before": _phrase_before(left)[0],
                      "after": _phrase_after(right)[0]})
    return {
        "quantities": _plain(rows),
        "not_read": [{"raw": u["raw"], "reason": u["reason"], "context": context} for u in unread],
        "figures_without_unit": _plain(loose),
    }
