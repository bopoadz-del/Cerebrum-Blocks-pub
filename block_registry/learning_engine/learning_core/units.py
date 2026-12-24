"""Units of the two figures of a correction: the same one, or two of one kind with an exact factor between them.

    factor("ft", "m")            # Fraction(381, 1250)
    factor("SAR/ft3", "SAR/m3")  # money per a measure: the measure is brought over, the money never
    factor("m", "kg")            # None
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from fractions import Fraction

_KINDS = {
    "length": {"mm": "0.001", "cm": "0.01", "dm": "0.1", "m": "1", "km": "1000", "in": "0.0254", "ft": "0.3048", "yd": "0.9144"},
    "area": {"mm2": "0.000001", "cm2": "0.0001", "m2": "1", "sqm": "1", "ha": "10000", "km2": "1000000", "in2": "0.00064516", "ft2": "0.09290304", "sqft": "0.09290304", "yd2": "0.83612736"},
    "volume": {"mm3": "0.000000001", "cm3": "0.000001", "ml": "0.000001", "l": "0.001", "m3": "1", "cum": "1", "cbm": "1", "in3": "0.000016387064", "ft3": "0.028316846592", "yd3": "0.764554857984"},
    "mass": {"g": "0.001", "kg": "1", "t": "1000", "tonne": "1000", "tonnes": "1000", "lb": "0.45359237", "lbs": "0.45359237"},
    "time": {"s": "1", "min": "60", "h": "3600", "hr": "3600", "hrs": "3600", "hour": "3600", "hours": "3600"},
    "force": {"N": "1", "kN": "1000", "MN": "1000000"},
    "pressure": {"Pa": "1", "kPa": "1000", "MPa": "1000000", "GPa": "1000000000", "bar": "100000"},
    "share": {"%": "0.01"},
}
_OF = {unit: (kind, Fraction(Decimal(size))) for kind, units in _KINDS.items() for unit, size in units.items()}


def _part(text: str) -> tuple[str, Fraction]:
    """(what kind it is, its size). A word that is not in the table, such as a currency or a working day, is a kind of its own."""
    word = re.sub(r"[\s.^*]", "", text)
    if word in _OF:
        return _OF[word]
    if word.isupper() and (found := _OF.get(word.lower())) and word != "MG":  # M3, KG; mPa is not MPa, so nothing else is guessed
        return found
    return word.casefold(), Fraction(1)


def factor(unit: str, to: str) -> Fraction | None:
    """What a figure in ``unit`` is multiplied by to be in ``to``; None when the two are not of one kind."""
    one, other = ([_part(p) for p in unicodedata.normalize("NFKC", text).split("/")] for text in (unit, to))
    if [kind for kind, _ in one] != [kind for kind, _ in other]:
        return None
    out = Fraction(1)
    for place, ((_, size), (_, wanted)) in enumerate(zip(one, other)):
        out *= size / wanted if place == 0 else wanted / size
    return out
