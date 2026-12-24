"""pint_validation — a 5-stage check of one figure.

The stages are syntactic / dimensional / physical / empirical / operational.
Call it after a calculation or any answer that carries a number, and do not
report a number that failed.

Input shape::

    {
        "value": 30000,                        # the figure
        "unit": "kPa",                         # optional; a currency may be part of it, as in SAR/m3
        "span": "12 m", "depth": "600 mm",     # optional; a beam's or floor member's own two lengths, each with its unit
        "claim": "...",                        # a sentence; it is not judged, see below
        "context": {
            "material_type": "concrete",       # with metric, picks the empirical range
            "metric": "compressive_mpa",
            "currency": "SAR",                 # optional; the unit's own currency goes before it
            "slack_factor": 2.0,               # optional; how far outside the range still passes, as borderline
            "strict": False,                   # optional; no slack at all
            "physical_min": 0,                 # optional; the caller's own bounds, in the unit of the value
            "physical_max": 1e9,
            "empirical_min": 100,
            "empirical_max": 250,
            "duration_weeks": 16,              # the operational stage compares these two
            "available_weeks": 8,
        }
    }

Output::

    {
        "status": "success",
        "overall": "pass" | "fail" | "not_judged",
        "stages": {<stage>: {"pass": True | False | None, "reason": str}, ...},
        "not_checked": [<stage>, ...],         # the stages whose pass is None
        "first_failure": Optional[str],
    }

What a sentence speaks of is not something code can know: two lengths far apart
may be a slender beam, or a wall, a pipe or a road. A claim on its own is
therefore "not_judged", and the answer says which fields to give instead.
"""
from __future__ import annotations

import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from app.core.one_call import NotOneCall, one_call
from app.core.universal_base import UniversalBlock
import logging

logger = logging.getLogger(__name__)


# Empirical sanity ranges live in config/empirical_ranges.json, keyed
# as `"<material>.<metric>.<currency>": [min, max]`. The file is
# operator-editable; learning_engine state at key `empirical_ranges`
# overrides the file when populated. Neither path requires a code
# change to add or refine a band.
#
# Keys use `<material>.<metric>.<currency>` strings (vs runtime tuples)
# so they survive JSON / DB round-trips cleanly. `__none__` is used as
# the currency slot for non-cost metrics (temperature, volume, etc.);
# `__any__` is the material wildcard for generic backstops.

_RANGES_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "config", "empirical_ranges.json")
_RANGES_OVERRIDE_ENV = "EMPIRICAL_RANGES_FILE"
_RANGES_CACHE: Optional[Dict[str, Tuple[float, float]]] = None
_RANGES_MTIME: float = 0.0


def _load_ranges() -> Dict[str, Tuple[float, float]]:
    """Reload the empirical ranges table when the on-disk JSON has
    changed, OR when learning_engine has a more recent override. The
    operator can edit ranges without a redeploy: next validation call
    picks up the new file. Learning-engine corrections shadow the file.
    """
    global _RANGES_CACHE, _RANGES_MTIME
    import json
    path = os.getenv(_RANGES_OVERRIDE_ENV) or _RANGES_PATH

    # File-based base layer.
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    if _RANGES_CACHE is None or mtime != _RANGES_MTIME:
        base: Dict[str, Tuple[float, float]] = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k, v in (data.get("ranges") or {}).items():
                if isinstance(v, (list, tuple)) and len(v) == 2:
                    base[k] = (float(v[0]), float(v[1]))
        except (OSError, ValueError):
            logger.debug(
                "swallowed %s in _load_ranges() — continuing",
                "(OSError, ValueError)", exc_info=True,
            )
        _RANGES_CACHE = base
        _RANGES_MTIME = mtime

    # learning_engine override layer — when it knows a better band from
    # real corrections, it wins.
    try:
        from app.blocks import BLOCK_REGISTRY
        from app.dependencies import block_instances, _create_block_instance
        if "learning_engine" in BLOCK_REGISTRY:
            inst = block_instances.get("learning_engine")
            if inst is None:
                inst = _create_block_instance(BLOCK_REGISTRY["learning_engine"])
                block_instances["learning_engine"] = inst
            getter = getattr(inst, "get_state", None) or getattr(inst, "state", None)
            if callable(getter):
                state = getter("empirical_ranges") if getter.__name__ == "get_state" else getter
                if isinstance(state, dict):
                    overrides = state.get("ranges") or state
                    if isinstance(overrides, dict):
                        for k, v in overrides.items():
                            if isinstance(v, (list, tuple)) and len(v) == 2:
                                _RANGES_CACHE[k] = (float(v[0]), float(v[1]))
    except Exception:
        logger.debug(
            "swallowed %s in _load_ranges() — continuing",
            "Exception", exc_info=True,
        )

    return _RANGES_CACHE


#: What each metric of the ranges file is measured in, and whether it is an amount of money. A figure is brought to
#: this unit before it is held to a range.
_METRIC_UNITS: Dict[str, Tuple[str, bool]] = {
    "rate_usd_per_m3": ("1/m**3", True),
    "rate_usd_per_kg": ("1/kg", True),
    "rate_usd_per_m2": ("1/m**2", True),
    "cost_usd": ("dimensionless", True),
    "volume_m3": ("m**3", False),
    "area_m2": ("m**2", False),
    "length_m": ("m", False),
    "weight_kg": ("kg", False),
    "compressive_mpa": ("MPa", False),
    "temperature_degc": ("degC", False),
    "duration_weeks": ("week", False),
    "percent": ("percent", False),
}

#: The ISO 4217 codes in use. Pint knows no currency, so one is taken off before the rest of a unit is checked.
_CURRENCIES = """
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD
CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD
GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT
LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR
NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP
STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VED VES VND VUV WST XAF XCD
XCG XOF XPF YER ZAR ZMW ZWG
""".split()
_CURRENCY_RE = re.compile(
    r"\b(?:" + "|".join(_CURRENCIES) + r"|(?i:USD|SAR|AED|EUR|GBP|JPY|CNY|AUD|CAD|KWD|QAR|BHD|OMR|INR|PKR))\b")

# Lazy singleton so the (expensive) Pint UnitRegistry is created once. If the
# environment cannot build it, we degrade gracefully instead of crashing.
_UREG: Optional[Any] = None


def _get_ureg() -> Optional[Any]:
    """Return a cached pint UnitRegistry, or None if Pint is unusable."""
    global _UREG
    if _UREG is not None:
        return _UREG
    try:
        import pint

        _UREG = pint.UnitRegistry()
        return _UREG
    except Exception as exc:
        # Production environments have seen SystemError / low-level failures
        # from Pint at registry creation time. Swallow them here so callers
        # can fall back to string-based checks instead of returning 500.
        logger.debug("Pint UnitRegistry unavailable (%s); string checks only", exc)
        return None


#: Site shorthand Pint does not know, or reads as something else (its "ton" is the American one).
_SHORTHAND = {
    "cum": "m**3", "cbm": "m**3", "sqm": "m**2", "sqft": "ft**2", "ton": "tonne", "tons": "tonne",
    "hr": "hour", "hrs": "hour", "pct": "percent", "%": "percent", "°c": "degC", "°f": "degF",
}


def _plain_unit(unit: str) -> str:
    """The unit as Pint writes it: m3, m³ and cum are m**3, also inside a longer unit such as kN/m2."""
    unit = unit.strip().replace("²", "2").replace("³", "3")
    unit = re.sub(r"\bdeg\s+([CF])\b", r"deg\1", unit)
    unit = re.sub(r"%|°?[A-Za-z]+", lambda m: _SHORTHAND.get(m.group(0).lower(), m.group(0)), unit)
    return re.sub(r"\b(m|mm|cm|km|in|ft|yd)([2-4])\b", r"\1**\2", unit)


def _split_unit(unit: str) -> Tuple[str, Optional[str]]:
    """(the unit without its currency, the currency). SAR/m3 is 1/m**3 in SAR; two currencies are none of them."""
    found = {c.upper() for c in _CURRENCY_RE.findall(unit)}
    if not found:
        return _plain_unit(unit), None
    return _plain_unit(_CURRENCY_RE.sub(" dimensionless ", unit)).strip(), found.pop() if len(found) == 1 else None


def _lookup_range(material: str, metric: str, currency: Optional[str]) -> Optional[Tuple[float, float]]:
    """The empirical (min, max) for the material and metric, else the one for any material.

    An amount of money is held to its own currency's range only; without a
    currency the metric's name says USD.
    """
    ranges = _load_ranges()
    for of in (material, "__any__"):
        for slot in ((currency or "USD").upper(), "__none__"):
            if rng := ranges.get(f"{of}.{metric}.{slot}"):
                return rng
    return None


def _infer_metric(value: Any, unit: Optional[str], ctx: Dict[str, Any]) -> Optional[str]:
    """Best-effort guess of the empirical-range key from unit + material_type.

    Caller can always override by setting `context.metric` explicitly. This
    just covers the common case where the result envelope already carries
    enough info to disambiguate.
    """
    if not unit:
        return None
    material = (ctx.get("material_type") or "").lower().strip()
    plain, currency = _split_unit(unit)
    plain = plain.replace(" ", "").replace("dimensionless/", "1/").lower()
    if currency:
        rates = {"1/m**3": ("rate_usd_per_m3", {"concrete", "excavation"}), "1/kg": ("rate_usd_per_kg", {"steel", "rebar"}),
                 "1/m**2": ("rate_usd_per_m2", {"formwork"})}
        metric, materials = rates.get(plain, (None, set()))
        return metric if material in materials else None

    if plain in {"kg", "kilogram", "kilograms"} and material in {"steel", "rebar"}:
        return "weight_kg"
    if plain in {"m**3", "cubicmeter", "cubic_meter", "cubicmeters"} and material in {"concrete", "excavation"}:
        return "volume_m3"
    if plain in {"m**2", "squaremeter", "square_meter", "squaremeters"} and material == "formwork":
        return "area_m2"
    if plain in {"m", "meter", "meters", "metre", "metres"} and material == "rebar":
        return "length_m"
    if plain in {"mpa", "megapascal"} and material == "concrete":
        return "compressive_mpa"
    if _is_temperature(unit):
        return "temperature_degc"
    if plain in {"weeks", "week"} and ctx.get("duration_weeks") is not None:
        return "duration_weeks"
    if plain == "percent":
        return "percent"
    return None


def _is_temperature(unit: Optional[str]) -> bool:
    """Whether the unit is one of temperature, or of a difference of temperatures."""
    ureg = _get_ureg() if unit else None
    if ureg is None:
        return bool(unit) and _plain_unit(unit).lower() in {"degc", "delta_degc", "celsius"}
    try:
        return ureg.Unit(_plain_unit(unit)).dimensionality == ureg.kelvin.dimensionality
    except Exception as exc:  # noqa: BLE001 - Pint raises many kinds; the dimensional stage says what is wrong with the unit
        logger.debug("pint_validation: %r is no unit of temperature, nor any other (%s)", unit, type(exc).__name__)
        return False


_EN_SMALL = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
    "ninety": 90,
}
_EN_SCALES = {"hundred": 100, "thousand": 1_000, "million": 1_000_000}
_EN_WORDS = set(_EN_SMALL) | set(_EN_SCALES) | {"and"}


def _en_words_to_int(words: list[str]) -> Optional[float]:
    if not words:
        return None
    total = 0
    current = 0
    saw = False
    for w in words:
        if w == "and":
            continue
        if w in _EN_SMALL:
            current += _EN_SMALL[w]
            saw = True
        elif w == "hundred":
            current = (current or 1) * 100
            saw = True
        elif w in _EN_SCALES:
            current = (current or 1) * _EN_SCALES[w]
            total += current
            current = 0
            saw = True
        else:
            return None
    return float(total + current) if saw else None


def _digitize_english_quantities(claim: str) -> str:
    """Rewrite 'forty metres' / 'fifty millimetre' as '40 metres' / '50 millimetre'."""
    tokens = re.findall(r"[A-Za-z]+|[\d,.]+|[^\sA-Za-z\d]", claim)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        run: list[str] = []
        j = i
        while j < len(tokens) and tokens[j].lower() in _EN_WORDS:
            run.append(tokens[j].lower())
            j += 1
        parsed = _en_words_to_int(run) if run else None
        if parsed is not None:
            out.append(str(int(parsed) if parsed == int(parsed) else parsed))
            i = j
            continue
        out.append(tokens[i])
        i += 1
    return " ".join(out)


#: A unit is short, and a power in it is a small one: pint would work "9**9**9 m" out, and that does not end.
_LONGEST_UNIT = 60
_WORKED_POWER_RE = re.compile(r"[\d)]\s*(?:\*\*|\^)|(?:\*\*|\^)\s*(?![-+]?\d{1,2}(?!\d))")


def _bad_context(ctx: Dict[str, Any]) -> Optional[str]:
    """Why the context cannot be used, or None. Its figures become numbers here."""
    for key in ("material_type", "metric", "currency"):
        if ctx.get(key) is not None and not isinstance(ctx[key], str):
            return f"context.{key} must be text (got {type(ctx[key]).__name__})"
    for key in ("physical_min", "physical_max", "empirical_min", "empirical_max", "duration_weeks", "available_weeks", "slack_factor"):
        if ctx.get(key) is None:
            continue
        if not _check_syntactic(ctx[key])["pass"]:
            return f"context.{key} must be a number"
        try:
            ctx[key] = float(ctx[key])
        except OverflowError:
            return f"context.{key} is too large"
    if ctx.get("strict") is not None and not isinstance(ctx["strict"], bool):
        return "context.strict must be true or false"
    if ctx.get("slack_factor") is not None and ctx["slack_factor"] < 1:
        return "context.slack_factor must be 1 or more"
    for kind in ("physical", "empirical"):
        low, high = ctx.get(f"{kind}_min"), ctx.get(f"{kind}_max")
        if low is not None and high is not None and low > high:
            return f"context.{kind}_min {low:g} is more than context.{kind}_max {high:g}"
    return None


#: Beyond this a beam or a floor member is not one that is built.
_MOST_SPAN_OVER_DEPTH = 50


def _metres(name: str, given: Any) -> float:
    """A length the caller names, such as "40 m" or "0,6 m", in metres. ValueError says what is wrong with it."""
    how = f"{name} must be a length with its unit, such as \"600 mm\""
    read = re.fullmatch(r"\s*(\d[\d,]*(?:\.\d+)?)\s*([A-Za-z]{1,12})\s*", given) if isinstance(given, str) else None
    ureg = _get_ureg()
    if read is None or ureg is None:
        raise ValueError(how)
    try:
        length = float(ureg.Quantity(_claimed(read.group(1)), read.group(2)).to("m").magnitude)
    except Exception:  # noqa: BLE001 - no unit, or not one of length
        raise ValueError(how) from None
    if not 0 < length < math.inf:
        raise ValueError(f"{name} must be more than 0")
    return length


def _claimed(figure: str) -> float:
    """A figure as people write it: a comma before three digits groups thousands, another one is a decimal comma."""
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?", figure):
        return float(figure.replace(",", ""))
    whole, comma, part = figure.partition(",")
    return float(f"{whole}.{part}") if comma and "," not in part and "." not in part else float(figure.replace(",", ""))


def _check_member(span: float, depth: float) -> Dict[str, Any]:
    """The span and the depth the caller named, in metres."""
    ratio = span / depth
    said = f"span/depth {ratio:.0f}:1 ({span:g} m / {depth:g} m)"
    if ratio > _MOST_SPAN_OVER_DEPTH:
        return {"pass": False, "reason": f"{said} is more than {_MOST_SPAN_OVER_DEPTH}:1, physically implausible for a beam or floor member"}
    return {"pass": True, "reason": f"{said} is within {_MOST_SPAN_OVER_DEPTH}:1 for a beam or floor member"}


def _not_checked(reason: str) -> Dict[str, Any]:
    return {"pass": None, "reason": reason}


def _check_syntactic(value: Any) -> Dict[str, Any]:
    if value is None:
        return {"pass": False, "reason": "value is None"}
    if isinstance(value, bool):
        return {"pass": False, "reason": "value is a bool, not a numeric"}
    if not isinstance(value, (int, float)):
        try:
            number = float(value)
        except Exception:
            return {"pass": False, "reason": f"value is not numeric (got {type(value).__name__})"}
        if not math.isfinite(number):
            return {"pass": False, "reason": f"value is non-finite ({value})"}
        return {"pass": True, "reason": "value is string-numeric; coerce before reporting"}
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return {"pass": False, "reason": f"value is non-finite ({value})"}
    return {"pass": True, "reason": "value is finite numeric"}


def _check_dimensional(value: float, unit: Optional[str], metric: str, unit_of_metric: Optional[Tuple[str, bool]]) -> Tuple[Dict[str, Any], Optional[float]]:
    """(the stage, the value in the metric's own unit or None when it cannot be brought to it).

    A currency is taken off first, since Pint knows none. A figure without a
    unit is read as being in the metric's, and the answer says so.
    """
    if not unit:
        if unit_of_metric:
            return _not_checked(f"no unit given: the value is read in the unit of {metric}"), value
        return _not_checked("no unit given"), value

    plain, currency = _split_unit(unit)
    ureg = _get_ureg()
    if ureg is None:
        same = unit_of_metric and plain.lower() == unit_of_metric[0].lower()
        return _not_checked("the unit library cannot be used here, so the unit was not checked"), value if same or not unit_of_metric else None
    try:
        given = ureg.Unit(plain)
    except Exception as exc:  # noqa: BLE001 - Pint raises many kinds for a text that is no unit
        return {"pass": False, "reason": f"unit '{unit}' not recognised ({type(exc).__name__}: {str(exc)[:120]})"}, None
    if not unit_of_metric:
        return {"pass": True, "reason": f"unit '{unit}' parsed as {given}" + (f" in {currency}" if currency else "")}, value

    wanted, money = unit_of_metric
    says = f"{metric} is measured in " + ("a currency" + wanted.replace("dimensionless", "").replace("1/", " per ") if money else wanted)
    if ureg.Unit(wanted).dimensionality != given.dimensionality or (_CURRENCY_RE.search(unit) and not money):
        return {"pass": False, "reason": f"unit '{unit}' does not fit: {says}"}, None
    try:
        # A difference of temperatures is a figure in degrees; only its size of degree is brought over.
        to = f"delta_{wanted}" if "delta_" in str(given) else wanted
        converted = float(ureg.Quantity(value, given).to(to).magnitude)
    except Exception as exc:  # noqa: BLE001
        return {"pass": False, "reason": f"unit '{unit}' cannot be brought to {wanted} ({type(exc).__name__})"}, None
    return {"pass": True, "reason": f"unit '{unit}' fits: {says}" + ("" if math.isclose(converted, value) else f"; the value is {converted:g} there")}, converted


def _below_absolute_zero(value: float, unit: Optional[str], ctx: Dict[str, Any]) -> bool:
    """Whether the value is a temperature colder than any can be. A difference of temperatures has no such end."""
    unit = unit or ("degC" if ctx.get("metric") == "temperature_degc" else None)
    if not _is_temperature(unit) or "delta" in unit.lower():
        return False
    ureg = _get_ureg()
    if ureg is None:
        return value < -273.15
    return float(ureg.Quantity(value, _plain_unit(unit)).to("kelvin").magnitude) < -1e-9


def _check_physical(value: float, unit: Optional[str], ctx: Dict[str, Any], bounded: Optional[float] = None) -> Dict[str, Any]:
    """Hard physical bounds: the caller's own, no temperature below absolute zero, and no negative quantity else.
    ``bounded``: the value in the unit the bounds are in, when that is another than its own."""
    if _below_absolute_zero(value, unit, ctx):
        return {"pass": False, "reason": f"value {value} {unit or 'degC'} is below absolute zero (write a difference of temperatures as delta_degC)"}
    pmin, pmax = ctx.get("physical_min"), ctx.get("physical_max")
    if pmin is None and not (_is_temperature(unit) or ctx.get("metric") == "temperature_degc"):
        pmin = 0.0
    value = value if bounded is None else bounded
    if pmin is not None and value < pmin:
        return {"pass": False, "reason": f"value {value} below physical_min {pmin}"}
    if pmax is not None and value > pmax:
        return {"pass": False, "reason": f"value {value} above physical_max {pmax}"}
    return {"pass": True, "reason": f"value {value} within physical bounds [{'none' if pmin is None else pmin}, {'none' if pmax is None else pmax}]"}


def _check_empirical(value: float, in_metric: Optional[float], unit: Optional[str], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """The caller's own bounds, or else the industry range for the material and metric.

    A range from the file is rough, so it has a slack: with `slack_factor`
    (2.0 when none is given) a value inside `[min/slack, max*slack]` passes and
    is flagged borderline. A bound the caller gives means what it says: it has
    slack only when the caller gives a slack_factor too. `strict` allows none.
    """
    own_min, own_max = ctx.get("empirical_min"), ctx.get("empirical_max")
    given_slack = ctx.get("slack_factor")
    if own_min is not None or own_max is not None:
        return _within(value, own_min, own_max, 1.0 if ctx.get("strict") else given_slack or 1.0, "the caller's range")

    material, metric = (ctx.get("material_type") or "").lower().strip(), (ctx.get("metric") or "").lower().strip()
    if not metric:
        return _not_checked("not checked: give context.metric and context.material_type, or empirical_min and empirical_max")
    if in_metric is None:
        return _not_checked(f"not checked: the value is not in a unit of {metric}")
    currency = (_split_unit(unit)[1] if unit else None) or (ctx.get("currency") or "").strip().upper() or None
    money = _METRIC_UNITS.get(metric, ("", False))[1]
    rng = _lookup_range(material, metric, currency)
    said = f"{material or 'any material'}, {metric}" + (f", {currency or 'USD, as no currency was given'}" if money else "")
    if rng is None:
        return _not_checked(f"not checked: no range is held for {said}")
    return _within(in_metric, *rng, 1.0 if ctx.get("strict") else given_slack or 2.0, f"the empirical range for {said}")


def _within(v: float, low: Optional[float], high: Optional[float], slack: float, what: str) -> Dict[str, Any]:
    """Where v stands to a range, either end of which may be open."""
    if low is not None and high is not None and low <= 0:
        # A range that spans or sits below zero (temperature, -40 to 500) widens by its own width instead.
        lowest, highest = low - (high - low) * (slack - 1.0), high + (high - low) * (slack - 1.0)
    else:
        lowest = None if low is None else min(low / slack, low * slack)
        highest = None if high is None else max(high * slack, high / slack)
    shown = f"{what} [{'none' if low is None else low}, {'none' if high is None else high}]"
    if (lowest is not None and v < lowest) or (highest is not None and v > highest):
        side = "below" if lowest is not None and v < lowest else "above"
        return {"pass": False, "reason": f"value {v} is {side} {shown}" + (f" and its {slack:g}x slack" if slack > 1 else ", with no slack (strict)")}
    if (low is not None and v < low) or (high is not None and v > high):
        return {"pass": True, "borderline": True, "reason": f"value {v} is outside {shown} and within its {slack:g}x slack: borderline"}
    return {"pass": True, "reason": f"value {v} is within {shown}"}


def _check_operational(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Compare paired fields when present (e.g. procurement vs. site need)."""
    duration = ctx.get("duration_weeks")
    available = ctx.get("available_weeks")
    if duration is None or available is None:
        return _not_checked("not checked: give context.duration_weeks and context.available_weeks")
    try:
        d, a = float(duration), float(available)
    except Exception:
        return {"pass": False, "reason": "operational fields not numeric"}
    if d <= a:
        return {"pass": True, "reason": f"duration {d}w fits available {a}w"}
    return {
        "pass": False,
        "reason": f"action not achievable: duration {d}w exceeds available {a}w (need {d - a}w more)",
    }


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "pint_validation", "status": status, "result": result, "error": error, "detail": detail}


#: What says of what the figure is: in ``context``, or beside the figure as every other field.
_OF_CONTEXT = ("slack_factor", "strict", "currency", "metric", "material_type")
TAKES = ("value", "unit", "context", "claim", "span", "depth", *_OF_CONTEXT)
#: The words of a context. Another one is refused: a limit under a wrong name would be one that nobody keeps.
CONTEXT = (*_OF_CONTEXT, "physical_min", "physical_max", "empirical_min", "empirical_max", "duration_weeks", "available_weeks", "span", "depth")
#: Names of one field: the Store puts a bare text under ``text``.
SAME = (("claim", "text", "description", "input", "url"),)


class PintValidationBlock(UniversalBlock):
    """Checks one figure in five stages, and says which of them it could not check."""

    name = "pint_validation"
    version = "1.2.0"
    description = (
        "Runnable 5-stage validation (syntactic / dimensional / physical / empirical / "
        "operational) for a figure with its unit. Says per stage whether it passed, failed or was "
        "not checked. A sentence alone is answered not_judged."
    )
    layer = 3
    tags = ["domain", "construction", "validation", "reasoning"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *(name for names in SAME for name in names))

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": (
                '{"value": 5.9, "unit": "degC", '
                '"context": {"material_type": "concrete", "metric": "temperature_degc"}}'
            ),
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "overall", "type": "text", "label": "Verdict"},
                {"name": "stages", "type": "json", "label": "Per-stage results"},
                {"name": "first_failure", "type": "text", "label": "First failed stage"},
            ],
        },
        "quick_actions": [
            {"icon": "", "label": "Validate", "prompt": "Run the 5-stage validation pipeline"},
        ],
    }

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        """Envelope wrapper over the donor's process() payload."""
        payload = await self.process(input_data, params)
        if payload.get("status") in ("error", "refused"):
            return _envelope("error", error=payload.get("error"), detail=payload)
        return _envelope("ok", result=payload)

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        both = [{} if place is None else dict(place) if isinstance(place, dict) else {"claim": place} for place in (input_data, params)]
        if not any(both):
            return {"status": "error", "error": "Provide {value, unit?, context?} as input"}
        try:  # each place by itself, so that every name below is the block's own
            both = [one_call(place, None, TAKES, SAME) for place in both]
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc)}
        contexts = [place.pop("context", None) or {} for place in both]
        if not all(isinstance(context, dict) for context in contexts):
            return {"status": "error", "error": "context must be an object, such as {\"metric\": \"volume_m3\"}"}
        try:
            contexts = [one_call(context, None, CONTEXT) for context in contexts]
        except NotOneCall as exc:
            return {"status": "error", "error": f"context: {exc}"}
        # a range the product gives is a limit, and slack makes it wider: only the product can say how much
        asked, product = ({**{k: place[k] for k in _OF_CONTEXT if k in place}, **context} for place, context in zip(both, contexts))
        if any(product.get(k) is not None for k in ("empirical_min", "empirical_max")) and asked.get("slack_factor") is not None and product.get("slack_factor") is None:
            return {"status": "error", "error": "slack_factor would widen the range that is said beside the input; what the product says is not the request's to change"}
        try:
            data = one_call(*both, TAKES, SAME)
            ctx = one_call(*contexts, CONTEXT)
            # one of these may stand in the context or beside the figure, and is one word in both
            ctx = one_call({k: data[k] for k in (*_OF_CONTEXT, "span", "depth") if k in data}, ctx)
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc)}
        value, unit = data.get("value"), data.get("unit")
        if unit is not None and not isinstance(unit, str):
            return {"status": "error", "error": f"unit must be text such as \"m3\" (got {type(unit).__name__})"}
        if unit and not unit.strip():
            return {"status": "error", "error": "unit is only spaces: give one such as \"m3\", or leave it out"}
        if unit and (len(unit) > _LONGEST_UNIT or _WORKED_POWER_RE.search(_plain_unit(unit))):
            return {"status": "error", "error": f"unit {unit[:40]!r} is not a unit: write it as m3, kN/m2 or m**3"}
        claim = data.get("claim")
        member = None
        named = {name: ctx.get(name) for name in ("span", "depth")}
        if any(v is not None for v in named.values()):
            try:
                member = _metres("span", named["span"]), _metres("depth", named["depth"])
            except ValueError as exc:
                return {"status": "error", "error": f"{exc}; span and depth are given together"}

        if why := _bad_context(ctx):
            return {"status": "error", "error": why}

        # With no figure there is nothing to check: spaces, or a sentence without one, are refused and never passed.
        if value is None and member is None:
            if not (claim and str(claim).strip()):
                return {"status": "error", "error": "Provide {value, unit?, context?}, or span and depth"}
            if not (isinstance(claim, str) and re.search(r"\d", _digitize_english_quantities(claim))):
                return {
                    "status": "error",
                    "error": "The claim holds no figure, so there is nothing to validate; give a value, or a claim with its figures",
                }

        # No single value: what the caller named is judged, and what a sentence says is not.
        if value is None:
            how = "not judged: code cannot know what the claim's figures are of. Give value, unit and context.metric, or a member's span and depth"
            why = "not checked: no value was given"
            verdict = self._verdict({
                "syntactic": _not_checked(how if member is None else why),
                "dimensional": {"pass": True, "reason": "span and depth are lengths"} if member else _not_checked(how),
                "physical": _check_member(*member) if member else _not_checked(how),
                "empirical": _not_checked(why),
                "operational": _check_operational(ctx),
            }, **({"claim": str(claim)[:500]} if claim else {}))
            if member is None and verdict["overall"] == "pass":  # the weeks fit; the claim itself was still not judged
                verdict["overall"] = "not_judged"
            return verdict

        if isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 10 ** 308:
            return {"status": "error", "error": "value is too large to check"}

        # Stage 1 — syntactic gates the rest.
        syntactic = _check_syntactic(value)
        if not syntactic["pass"]:
            skipped = _not_checked("skipped — syntactic failed")
            return self._verdict({"syntactic": syntactic, "dimensional": skipped, "physical": skipped, "empirical": skipped, "operational": skipped})

        # Coerce stringy-numeric to float before continuing.
        v = float(value) if not isinstance(value, (int, float)) else value

        # Infer metric from unit + material_type when caller didn't spell it out.
        inferred = None
        if not ctx.get("metric"):
            inferred = ctx["metric"] = _infer_metric(v, unit, ctx)

        metric = (ctx.get("metric") or "").lower().strip()
        dimensional, in_metric = _check_dimensional(v, unit, metric, _METRIC_UNITS.get(metric))
        # Bounds and their metric from the product, and the unit from the request: the bounds are in the metric's own unit,
        # or 39 km3 would pass a limit of 40 m3.
        bounded = in_metric if in_metric is not None and product.get("metric") and both[1].get("unit") is None and any(
            product.get(k) is not None for k in ("physical_min", "physical_max", "empirical_min", "empirical_max")) else v
        physical = _check_physical(v, unit, ctx, bounded)
        if member and physical["pass"]:
            physical = _check_member(*member)
        empirical = _check_empirical(bounded, in_metric, unit, ctx)
        more = {"borderline": True} if empirical.get("borderline") else {}
        if inferred:
            more["metric_inferred"] = inferred
        return {**self._verdict({
            "syntactic": syntactic,
            "dimensional": dimensional,
            "physical": physical,
            "empirical": empirical,
            "operational": _check_operational(ctx),
        }), "value": v, "unit": unit, **more}

    @staticmethod
    def _verdict(stages: Dict[str, Dict[str, Any]], **more: Any) -> Dict[str, Any]:
        """fail when a stage failed, pass when one passed and none failed, not_judged when none could be checked."""
        failed: List[str] = [name for name, stage in stages.items() if stage["pass"] is False]
        passed = [name for name, stage in stages.items() if stage["pass"] is True]
        return {
            "status": "success",
            "overall": "fail" if failed else "pass" if passed else "not_judged",
            "stages": stages,
            "not_checked": [name for name, stage in stages.items() if stage["pass"] is None],
            "first_failure": failed[0] if failed else None,
            **more,
        }
