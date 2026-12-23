"""Formula registry: every calculation declares what it takes, in which unit and range, and what it gives.

A formula is registered by declaring it where it is defined::

    @formula(owner="base", display_name="Rectangular volume",
             description="Volume of a rectangular prism.",
             inputs={"length_m": Param("m", 0, 1000, label="length")},
             outputs={"volume_m3": "m3"})
    def some_volume(length_m): ...

Each input is a :class:`Param`: its unit, the range a supplied value must lie
in and the words a user reads for it. Its type is its annotation in the
function signature. ``normalise_inputs`` is the one reading of what a caller
supplies: a value written in another unit of the same kind is converted, and
one of the wrong kind, type or size is refused with the reason, never run.
"""
from __future__ import annotations

import contextvars
import decimal as _decimal
import importlib
import inspect
import logging as _logging
import math
import re
import sys as _sys
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from .currencies import CODES

#: The files that declare formulas. A new one is added here.
MODULES = (
    "base.arithmetic", "base.calendar_dates", "base.concrete", "base.costs", "base.diaphragm_wall",
    "base.earthwork", "base.tolerance", "base.units",
    "quantities.cost_buildups", "quantities.earthwork", "quantities.materials", "quantities.takeoff",
    "commercial.claims", "commercial.labour_material_reconciliation", "commercial.leed",
    "commercial.payments", "commercial.returns",
)

#: Which group a formula belongs to.
OWNERS = ("base", "quantities", "commercial")

_log = _logging.getLogger(__name__)

#: Kinds an input's annotation gives it. Only numeric kinds carry a range.
NUMERIC_KINDS = ("number", "integer", "series")


@dataclass(frozen=True)
class Param:
    """One input as declared: unit, inclusive range of a supplied value (in
    the unit the function receives) and the words a user reads."""
    unit: str = "-"
    lo: Optional[float] = None
    hi: Optional[float] = None
    label: str = ""
    #: The range begins above ``lo``: ``lo`` itself is not accepted ("more
    #: than 0"). For a quantity that must be positive but has no smallest
    #: value worth naming.
    above_lo: bool = False
    #: Required or optional where the signature alone does not say it (no
    #: default = required).
    required: Optional[bool] = None
    #: For an amount that can be stated either way, which one this input
    #: takes (``BASES``): this period's amount or the total to date. Empty
    #: when the amount has only one reading.
    basis: str = ""
    #: The input whose value is this input's unit (``quantity_unit`` for
    #: ``quantity``). A unit written in this input's value is converted into
    #: that input's unit when it is the same kind, refused naming both when
    #: it is not, and taken as that input's value when it is blank. Empty
    #: when the unit is the fixed ``unit`` above.
    unit_from: str = ""

    def __post_init__(self) -> None:
        if self.basis and self.basis not in BASES:
            raise ValueError(f"basis must be one of {BASES}, not {self.basis!r}")

#: The bases an amount input can declare: the amount for this period alone,
#: or the total to date (which includes every earlier period).
BASES = ("period", "cumulative")


@dataclass(frozen=True)
class ParamSpec:
    name: str
    kind: str
    unit: str
    lo: Optional[float]
    hi: Optional[float]
    label: str
    required: bool
    default: Any = None
    basis: str = ""
    above_lo: bool = False
    unit_from: str = ""


@dataclass(frozen=True)
class FormulaSpec:
    name: str
    fn: Callable[..., Any]
    owner: str
    description: str
    display_name: str = ""
    inputs: Dict[str, str] = field(default_factory=dict)
    outputs: Dict[str, str] = field(default_factory=dict)
    params: Dict[str, Param] = field(default_factory=dict)
    #: The one output an answer leads with (empty: none declared).
    main_output: str = ""
    #: Alternative-required input sets: at least one name in each inner group
    #: must be supplied (e.g. EVM accepts ``pv`` OR ``bcws``). Declared on the
    #: formula so the requirement lives with the kernel, not a central table.
    required_groups: Tuple[Tuple[str, ...], ...] = ()
    #: The published standard / code the formula implements (empty: none declared).
    standard: str = ""
    when_to_use: str = ""
    #: Input names in a convention this formula does not take (an old name,
    #: or a fraction where the formula takes a percent): name -> the message
    #: that names the form it does take. A call that passes one is refused
    #: with that message, never read in another unit.
    refuses: Dict[str, str] = field(default_factory=dict)

_REGISTRY: Dict[str, FormulaSpec] = {}


def _declared_param(value: Union[str, Param]) -> Param:
    return value if isinstance(value, Param) else Param(unit=str(value or "-"))


def formula(
    *,
    owner: str,
    description: str,
    display_name: str,
    inputs: Dict[str, Union[str, Param]],
    outputs: Dict[str, str],
    name: Optional[str] = None,
    main_output: str = "",
    required_groups: Tuple[Tuple[str, ...], ...] = (),
    standard: str = "",
    when_to_use: str = "",
    refuses: Optional[Dict[str, str]] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Declare a formula. Raises at import on an unknown owner, an empty
    description, an empty display name or a duplicate name -- a formula
    without an owner, a description or a name a user can read cannot be
    registered at all."""
    if owner not in OWNERS:
        raise ValueError(f"unknown formula owner {owner!r}; one of {OWNERS}")
    if not (description or "").strip():
        raise ValueError("a formula needs a description")
    if not (display_name or "").strip():
        raise ValueError("a formula needs a display_name")
    if main_output and main_output not in outputs:
        raise ValueError(f"main_output {main_output!r} is not one of the declared outputs")
    for old, message in (refuses or {}).items():
        if old in inputs:
            raise ValueError(f"refused input {old!r} is also a declared input")
        if not (message or "").strip():
            raise ValueError(f"refused input {old!r} needs the message that names the right form")

    def _register(fn: Callable[..., Any]) -> Callable[..., Any]:
        key = name or fn.__name__
        existing = _REGISTRY.get(key)
        if existing is not None and existing.fn is not fn:
            raise ValueError(f"formula {key!r} is declared twice")
        params = {k: _declared_param(v) for k, v in inputs.items()}
        _REGISTRY[key] = FormulaSpec(key, fn, owner, description.strip(),
                                     display_name.strip(),
                                     {k: p.unit for k, p in params.items()},
                                     dict(outputs), params, main_output,
                                     tuple(tuple(g) for g in required_groups),
                                     (standard or "").strip(),
                                     (when_to_use or "").strip(), {k: v.strip() for k, v in (refuses or {}).items()})
        fn.__formula__ = _REGISTRY[key]  # type: ignore[attr-defined]
        return fn

    return _register


def all_specs() -> List[FormulaSpec]:
    _load_all()
    return [spec for _key, spec in sorted(_REGISTRY.items())]


def get(name: str) -> Optional[FormulaSpec]:
    _load_all()
    return _REGISTRY.get(name)


@dataclass(frozen=True)
class Constant:
    """A fixed number a calculator's body applies (a unit weight, a code
    factor, a waste allowance): its value, unit, what it is, and the written
    source that states it. ``source`` None means no source is recorded yet;
    the result then says the constant still needs one, never hides it."""

    value: float
    unit: str
    meaning: str
    source: Optional[str] = None


def _range_words(lo: Optional[float], hi: Optional[float], unit: str, above_lo: bool = False) -> str:
    """The declared range as a reader sees it (``1 to 5 ratio``; with a
    lower bound that is not itself accepted, ``more than 0, up to 5 ratio``)."""
    if lo is not None and hi is not None:
        span = f"more than {lo:g}, up to {hi:g}" if above_lo else f"{lo:g} to {hi:g}"
    elif lo is not None:
        span = f"more than {lo:g}" if above_lo else f"at least {lo:g}"
    else:
        span = f"at most {hi:g}"
    return f"{span} {unit}" if unit and unit != "-" else span

_CONSTANT_READS: "contextvars.ContextVar[Optional[List[Tuple[str, Constant]]]]" = (
    contextvars.ContextVar("formula_constant_reads", default=None)
)


class Constants:
    """A calculator module's declared constants, read as attributes::

        _K = Constants(soil_unit_weight=Constant(18.0, "kN/m3", "soil unit weight"))
        net_q = q - depth_m * _K.soil_unit_weight

    A read returns the plain value. While the door records (see
    :func:`recording_constants`), each read is noted, so the result states
    exactly the constants this run applied -- not every one declared.
    """

    def __init__(self, **declared: Constant) -> None:
        for key, c in declared.items():
            if not isinstance(c, Constant):
                raise TypeError(f"constant {key} must be declared as a Constant")
        object.__setattr__(self, "_declared", dict(declared))

    def __getattr__(self, name: str) -> float:
        declared = object.__getattribute__(self, "_declared")
        if name not in declared:
            raise AttributeError(name)
        c = declared[name]
        reads = _CONSTANT_READS.get()
        if reads is not None:
            reads.append((name, c))
        return c.value

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("declared constants are read-only")

    def declared(self) -> Dict[str, Constant]:
        return dict(object.__getattribute__(self, "_declared"))


class recording_constants:
    """Context manager: the rows of every declared constant read inside it,
    once each, in first-read order (``rows`` after exit)."""

    def __init__(self) -> None:
        self.rows: List[Dict[str, Any]] = []
        self._token: Any = None
        self._reads: List[Tuple[str, Constant]] = []

    def __enter__(self) -> "recording_constants":
        self._token = _CONSTANT_READS.set(self._reads)
        return self

    def __exit__(self, *exc: Any) -> None:
        _CONSTANT_READS.reset(self._token)
        seen: set = set()
        for name, c in self._reads:
            if name in seen:
                continue
            seen.add(name)
            row: Dict[str, Any] = {
                "name": name, "value": c.value, "unit": c.unit, "meaning": c.meaning,
            }
            if c.source:
                row["source"] = c.source
            else:
                row["needs_source"] = True
            self.rows.append(row)


def written_method(fn: Callable[..., Any]) -> str:
    """The method a calculator states in its own words: its docstring's first
    paragraph plus every paragraph that writes an equation (holds ``=``).

    A coefficient or factor the body applies (the 384 of 5wL^4/384EI, a
    partial factor) is stated where the calculator writes its formula; the
    door carries that text so the result says how it was computed. Paragraphs
    with no equation after the first are left out. Empty when the calculator
    has no docstring.
    """
    doc = inspect.getdoc(inspect.unwrap(fn)) or ""
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", doc)]
    paragraphs = [p for p in paragraphs if p]
    if not paragraphs:
        return ""
    kept = [paragraphs[0]] + [p for p in paragraphs[1:] if "=" in p]
    return "\n".join(kept)

_loaded = False


def _load_all() -> None:
    global _loaded
    if _loaded:
        return
    for mod in MODULES:
        importlib.import_module(f".{mod}", __package__)
    _loaded = True


def annotation_kind(annotation: Any, default: Any = inspect.Parameter.empty) -> str:
    """``number``, ``integer``, ``series`` (a list of numbers), ``flag``,
    ``table`` (rows or a mapping) or ``text`` -- read from the signature."""
    if annotation is inspect.Parameter.empty:
        if isinstance(default, bool):
            return "flag"
        if isinstance(default, int):
            return "integer"
        return "number" if isinstance(default, float) else "text"
    if isinstance(annotation, type):
        raw = annotation.__name__
    else:
        raw = str(annotation)
    low = raw.replace("typing.", "").replace(" ", "").lower()
    if "bool" in low:
        return "flag"
    if "dict" in low:
        return "table"
    if "list[" in low or low in ("list", "optional[list]"):
        return "series"
    if "float" in low:
        return "number"
    if "int" in low:
        return "integer"
    return "text"


def parameters(spec: FormulaSpec) -> Dict[str, ParamSpec]:
    """Every declared input of ``spec`` with its kind from the signature."""
    sig = inspect.signature(spec.fn)
    out: Dict[str, ParamSpec] = {}
    for key, declared in spec.params.items():
        param = sig.parameters.get(key)
        if param is None:
            continue
        no_default = param.default is inspect.Parameter.empty
        # A declared required / optional wins over the signature: an input
        # can carry a default for the function's own sake and still be a
        # figure the user must give.
        required = no_default if declared.required is None else bool(declared.required)
        out[key] = ParamSpec(
            name=key, kind=annotation_kind(param.annotation, param.default),
            unit=declared.unit, lo=declared.lo, hi=declared.hi,
            label=declared.label, required=required,
            default=None if no_default else param.default,
            basis=declared.basis, above_lo=declared.above_lo,
            unit_from=declared.unit_from,
        )
    return out

_YES = ("true", "yes", "y", "1", "on")

_NO = ("false", "no", "n", "0", "off")


def _rejection(spec: ParamSpec, value: Any, reason: str) -> Dict[str, Any]:
    return {"parameter": spec.name, "label": spec.label, "unit": spec.unit, "value": value,
            "reason": reason, "lo": spec.lo, "hi": spec.hi, "kind": spec.kind,
            "above_lo": spec.above_lo}

_SIGN_SPACE_RE = re.compile(r"^([+\-])\s+")

#: The smallest whole number a float cannot hold: the largest float plus half
#: of its last place, where rounding goes to infinity. Read from the
#: platform's own float format, not written out.
_PAST_FLOAT = 2 ** _sys.float_info.max_exp - 2 ** (
    _sys.float_info.max_exp - _sys.float_info.mant_dig - 1)


def figure_value(value: Any) -> Optional[float]:
    """The finite number a figure writes ("1,250", "- 3e1") or a caller
    passes (an int or a float), or None. None for a bool, for text that is
    not a number, and for any figure with no finite size: nan, inf, a whole
    number or an exponent past what a float holds. The one place a figure
    becomes a number; it never raises, so every caller can refuse what it
    could not read in words instead of failing."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = _SIGN_SPACE_RE.sub(r"\1", value.strip()).replace(",", "")
        try:
            # float() of text has no digit limit: a figure past a float is inf.
            number = float(text)
        except ValueError:
            _log.debug("figure_value: %.40r is not a number", value)
            return None
    elif isinstance(value, float):
        number = value
    elif isinstance(value, int):
        # A whole number at or past the halfway point above the largest float
        # rounds to infinity: no float holds it. Decided by integer
        # comparison, so nothing here can overflow.
        if abs(value) >= _PAST_FLOAT:
            return None
        number = float(value)
    else:
        return None
    return number if math.isfinite(number) else None

#: From this size on a float no longer holds every whole number: the float
#: format's own significand width, read from the platform, not written out.
_EXACT_WHOLE = 2 ** _sys.float_info.mant_dig


def scaled_figure(text: str, factor: float) -> Optional[float]:
    """A written figure times its magnitude word ("2.5 million" -> 2500000),
    worked out in decimal at the figure's own length so nothing is rounded
    before the product is known. None when the product cannot be shown as
    the user wrote it: the figure is not finite, or the product is not finite
    or at or above the size where a float stops holding every whole number;
    the caller then leaves the text as written. A whole product below that
    size is taken from the decimal product, so every digit is kept
    ("9007199254740.991 thousand" -> 9007199254740991). A product with a
    fraction is the float nearest it, the same float the product written
    plainly is read as ("1.23456789012345678 thousand" reads as
    "1234.56789012345678")."""
    if figure_value(text) is None:
        return None
    digits = _SIGN_SPACE_RE.sub(r"\1", str(text).strip()).replace(",", "")
    with _decimal.localcontext() as ctx:
        ctx.prec = len(digits) + 20
        exact = _decimal.Decimal(digits) * _decimal.Decimal(factor)
    # The float nearest the decimal product, never the float multiply: below
    # the limit a whole product is held exactly, every digit kept.
    number = float(exact)
    if not math.isfinite(number) or abs(number) >= _EXACT_WHOLE:
        return None
    return number


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return figure_value(value)


def _in_range(spec: ParamSpec, number: float) -> bool:
    # Written as "is it inside", never "is it outside": NaN compares False to
    # every bound, so it is inside no range that has one.
    if spec.lo is not None and not (number > spec.lo if spec.above_lo else number >= spec.lo):
        return False
    return spec.hi is None or number <= spec.hi

_SI_PREFIX = {"G": 1e9, "M": 1e6, "k": 1e3, "": 1.0, "c": 1e-2, "m": 1e-3}

_SI_UNIT_RE = re.compile(r"^(G|M|k|c|m|)(m|N|Pa|g)([1-4])?$")


def percent_reading(spec: ParamSpec) -> Optional[str]:
    """How a percentage reads on this input, from the formula's declared unit
    alone, never its name, label, wording or range: "factor" for an input
    declared in the unit ``factor`` (a multiplier, 1 for none: 25% is 1.25);
    "share" for a declared fraction, or a ratio declared within 0 to 1 (25%
    is 0.25, as main already read it); None for anything else, where a
    percentage is not read as a factor (a safety factor, a slenderness limit
    or any other ratio is never 1 plus a share)."""
    from .base.units import parse_unit

    declared = parse_unit(spec.unit or "")
    if declared is None:
        return None
    if declared.dimension == "factor":
        return "factor"
    if declared.dimension == "fraction":
        return "share"
    if (declared.dimension == "ratio" and spec.hi is not None and spec.hi <= 1
            and (spec.lo is None or spec.lo >= 0)):
        return "share"
    return None


def _is_factor(spec: ParamSpec) -> bool:
    """An input a percentage reads on as 1 plus that share (``percent_reading``)."""
    return percent_reading(spec) == "factor"


def percent_as_factor(spec: ParamSpec, number: float, written: Any) -> Optional[float]:
    """The factor a percentage written with its sign stands for on a factor
    input (``_is_factor``): 25% is 1.25. None for any figure not written as a
    percentage, and for a share of 100% or more, which is refused by name
    (``percent_whole_or_more``)."""
    if written is None or getattr(written, "dimension", "") != "fraction" or not _is_factor(spec):
        return None
    share = number * written.scale
    if share >= 1:
        return None
    # A negative percentage is 1 less that share (-5% is 0.95): it is read so
    # that the declared range, not a wrong reason, refuses it where 1 is the
    # least the factor can be.
    return round(1 + share, 12)


def percent_whole_or_more(spec: ParamSpec, number: float, written: Any) -> bool:
    """A percentage written with its sign on a factor input that is 100% or
    more: it can say the uplift (200% more, a factor of 3) or the whole
    (200% of, a factor of 2), so it is refused with that reason named and
    never read either way."""
    if written is None or getattr(written, "dimension", "") != "fraction" or not _is_factor(spec):
        return False
    return number * written.scale >= 1


def factor_hint(spec: ParamSpec, number: float) -> Optional[Dict[str, Any]]:
    """For a bare figure refused on a factor input (``percent_reading``, from
    the declared unit and range): the form that reads it as a percentage, the
    figure with its % sign, and the factor that gives (25% is 1.25), when that
    factor is in range. None otherwise, a share input included: a share
    refusal names its range alone. The figure itself is never read this way:
    only the refusal names the form."""
    # A figure below 1 is not written as a percentage (0.15 is not 0.15%),
    # so it gets no hint: the refusal names the range alone.
    if percent_reading(spec) != "factor" or not 1 <= number < 100:
        return None
    value = round(1 + number / 100, 12)
    if not _in_range(spec, value):
        return None
    return {"written": f"{written_in_full(number)}%", "factor": value, "reads": "factor"}

#: A content per unit volume whose amount is often written in the larger unit
#: (a mix content of 1.839 t per m3 for 1839 kg per m3): the declared unit,
#: the other unit it is written in, and how many declared units one of that
#: unit is. Owner's policy 12 Dec, P4: the figure is refused in the declared
#: unit and the refusal names what it would be.
_PER_VOLUME_SCALES = {
    "kg/m3": ("t/m3", 1000.0),
    "L/m3": ("m3/m3", 1000.0),
    "l/m3": ("m3/m3", 1000.0),
}


def scale_hint(spec: ParamSpec, number: float) -> Optional[Dict[str, Any]]:
    """The other prefix of the declared SI unit under which an out-of-range
    figure lands in range -- the one nearest the middle of the range when
    several do -- or None. A content per m3 (kg/m3, L/m3) is also read in
    its larger unit (t/m3, m3/m3) when that puts it in range."""
    per_volume = _PER_VOLUME_SCALES.get(spec.unit or "")
    if per_volume is not None:
        other, factor = per_volume
        converted = number * factor
        if number > 0 and _in_range(spec, converted):
            return {"unit": other, "value": converted, "exponent": round(math.log10(factor))}
        return None
    m = _SI_UNIT_RE.match(spec.unit or "")
    if not m or number <= 0 or spec.lo is None or spec.hi is None or spec.hi <= 0:
        return None
    prefix, base, power = m.group(1), m.group(2), int(m.group(3) or 1)
    centre = (math.log10(max(spec.lo, spec.hi * 1e-12)) + math.log10(spec.hi)) / 2
    best: Optional[Dict[str, Any]] = None
    for other, size in _SI_PREFIX.items():
        if other == prefix:
            continue
        factor = (size / _SI_PREFIX[prefix]) ** power
        converted = number * factor
        if not _in_range(spec, converted) or converted <= 0:
            continue
        distance = abs(math.log10(converted) - centre)
        if best is None or distance < best["distance"]:
            best = {"unit": f"{other}{base}{power if power > 1 else ''}",
                    "value": converted, "exponent": round(math.log10(factor)), "distance": distance}
    if best is not None:
        best.pop("distance")
    return best

#: The exponent of a figure, part of the figure: "1.25e+06" is 1250000. A
#: figure never ends in front of a written exponent, so no pattern built on
#: these can give the exponent back and read "4e2 (approx)" as 4 with a unit
#: "e2 (approx)". Every figure pattern below ends with it.
EXPONENT = r"(?:[eE][-+]?\d+|(?![eE][-+]?\d))"

#: A signed figure as people write it: "-0.2", "1,250", ".5", "3e-4".
#: A comma groups thousands, three digits to a group ("1,250", "12,500").
#: A comma that is not a group of three digits is not part of a number.
#: The grouped form needs at least one comma group and the whole integer
#: ends on a digit boundary, so no branch can match a strict prefix of a
#: longer digit run ("2041" is never read as "204" where nothing anchors
#: the end of the match).
_THOUSANDS = r"\d{1,3}(?:,\d{3})+"

SIGNED_NUMBER = r"[-+]?(?:(?:" + _THOUSANDS + r"|\d+)(?!\d)(?:\.\d*)?|\.\d+)" + EXPONENT

_VALUE_UNIT_RE = re.compile(
    rf"^\s*({SIGNED_NUMBER})\s*((?:1\s*/|[A-Za-z%°µμ‰'\"]).*?)?\s*[.,;]?\s*$")

_UNIT_VALUE_RE = re.compile(
    rf"^\s*([A-Z]{{3}})\s*({SIGNED_NUMBER})\s*([A-Za-z/][\w /\-]*?)?\s*$")


def _unit_head(text: str) -> str:
    """The unit at the start of ``text``: "m long" -> "m"; the whole text
    when no leading run of words is a unit the converter knows."""
    from .base.units import parse_unit

    words = text.split()
    for end in range(len(words), 0, -1):
        head = " ".join(words[:end])
        if parse_unit(head) is not None:
            return head
    return text.strip()


#: A second figure after the unit: "5 m 20 cm", "5 m or 6 m", "3 x 4". A digit inside a word ("M20 bolts") is a name.
_SECOND_FIGURE_RE = re.compile(r"(?<![A-Za-z\d])\.?\d|^[xX×]\s*\d")


def value_and_unit(value: Any) -> Optional[Tuple[float, str]]:
    """``"20 ft"`` -> (20.0, "ft"); ``{"value": 20, "unit": "ft"}`` likewise;
    ``"AED 5,000"`` -> (5000.0, "AED"). None for anything without a written unit, or with a second figure."""
    from .base.units import normalise_rate, parse_unit
    if isinstance(value, dict) and "value" in value and value.get("unit"):
        number = _number(value["value"])
        if number is None and isinstance(value["value"], str):
            parsed = value_and_unit(value["value"])
            number = parsed[0] if parsed else None
        return (number, str(value["unit"]).strip()) if number is not None else None
    if not isinstance(value, str) or unapplied_magnitude(value):
        return None
    m = _UNIT_VALUE_RE.match(value)
    # "SAR 1,200 per day" / "Per Day" / "perday" / "daily": the currency,
    # then what it is per, in the one spelling normalise_rate gives. A tail
    # that is not a rate is not this form.
    rate = normalise_rate(m.group(3)) if m and m.group(3) else ""
    if m and (not m.group(3) or rate.startswith("/")):
        number = figure_value(m.group(2))
        return (number, m.group(1) + rate) if number is not None else None
    m = _VALUE_UNIT_RE.match(value)
    if not m or not m.group(2):
        return None
    number, head = figure_value(m.group(1)), _unit_head(m.group(2))
    # Two figures in one value are not one figure: the second is never dropped, the whole is refused.
    tail = m.group(2).strip()
    if _SECOND_FIGURE_RE.search(tail[len(head):].strip() if parse_unit(head) else tail):
        return None
    return (number, head) if number is not None else None


def conversion_context(values: Dict[str, Any]) -> Dict[str, Any]:
    """Crew size, working hours per day and working days per week, as numbers, when given."""
    from .base.units import CONVERSION_CONTEXT

    out: Dict[str, Any] = {}
    for key in CONVERSION_CONTEXT:
        raw = values.get(key)
        number = _number(raw)
        if number is None:
            parsed = value_and_unit(raw)
            number = parsed[0] if parsed else None
            if number is None and isinstance(raw, str):
                number = figure_value(raw)
        if number is not None:
            out[key] = number
    return out


def written_in_full(number: Any) -> str:
    """The figure written out in full, so a reader gets back the same number:
    every digit the float holds, never an exponent ("1234567890",
    "0.00002"). A value no float holds (inf, nan) is written by its name."""
    from decimal import Decimal

    value = float(number)
    if value != value or value in (float("inf"), float("-inf")):
        return repr(value)
    if value.is_integer():
        return str(int(value))
    return format(Decimal(repr(value)), "f")


def percent_from_fraction(fraction: Any) -> str:
    """The percent a fraction stands for, written out in full from the exact
    decimal the reader typed ("0.15" -> "15", "1e-13" -> "0.00000000001",
    "0.123456789012345" -> "12.3456789012345"): no float noise, no rounding
    away, never an exponent. Used where a fraction typed into a percent field
    is refused with the figure to write instead."""
    from decimal import Decimal

    shown = Decimal(repr(float(fraction))) * 100
    return format(shown.normalize(), "f")


def written_number(number: float) -> str:
    """``number`` as a person writes it: "3,200,000", "0.00001", "6.3"."""
    if float(number).is_integer() and abs(number) < 1e15:
        return f"{int(number):,}"
    text = f"{number:.6g}"
    if "e" in text:
        text = f"{number:.12f}".rstrip("0").rstrip(".")
    return text


def _unit_rejection(spec: ParamSpec, value: Any, reason: str, **extra: Any) -> Dict[str, Any]:
    row = _rejection(spec, value, reason)
    row.update(extra)
    return row

# Declared units that carry no dimension: a figure in them is a plain number.
_DIMENSIONLESS = frozenset({"count", "ratio", "factor"})

#: Dimensions that measure an amount of work/material. A "count" input here
#: means "units of work, as per the rate" (m2 of blockwork, m3 of concrete),
#: so a stated measurement in one of these is accepted and carried through.
#: "count" itself is the declared dimension and is handled above without a
#: conversion; any other written dimension (a force, a time, a fraction, ...)
#: is refused.
_COUNTABLE_MEASURES = frozenset({"length", "area", "volume", "mass"})


#: A day and a week of work, by the length on the clock of the unit written: how many times the working hours per day
#: and the working days per week go into one.
_WORKED = {24.0: (1, 0), 168.0: (1, 1)}


def _on_working_time(number: float, unit: str, target: str,
                     context: Dict[str, Any]) -> Tuple[Optional[float], str, str, List[str], List[str]]:
    """A rate or an effort per day or week put into one per another time
    ("800 SAR/day" where the rate is per hour): the number and the two units
    left to convert, in hours, what is still to be given and what was used. A day is the
    working hours per day and a week the working days per week, both asked
    for: nobody works 24 hours a day or 168 a week. None for the number when
    there is no such time in the two units."""
    from .base.units import normalise_rate, parse_unit

    hours = days = 0
    left = []
    for text, side in ((unit, 1), (target, -1)):
        parts = normalise_rate(text).split("/")
        for place, part in enumerate(parts):
            u = parse_unit(part)
            if u is None or u.dimension not in ("time", "working time", "labour effort"):
                continue
            effort = (len(u.needs) > 0, len(u.needs) > 1) if u.needs else _WORKED.get(u.scale) if u.dimension == "time" else None
            if effort is None:
                continue
            power = side * (1 if place == 0 else -1)
            hours, days = hours + power * effort[0], days + power * effort[1]
            parts[place] = "h"
        left.append("/".join(parts))
    if left == [unit, target]:
        return None, unit, target, [], []
    used = [key for key, power in (("hours_per_day", hours), ("days_per_week", days)) if power]
    needs = [key for key in used if not (_number(context.get(key)) or 0) > 0]
    if not needs:
        number *= (context["hours_per_day"] ** hours if hours else 1) * (context["days_per_week"] ** days if days else 1)
    return number, left[0], left[1], needs, used


def of_a_crew(unit: Any) -> bool:
    """A unit that counts the time of a whole crew ("crew-days", "crew-day/m2"). The unit table holds a crew-day at one
    person's hours, so it is not put into man-hours: how many people the crew has would be lost."""
    from .base.units import normalise_rate, unit_key

    return unit_key(normalise_rate(unit).split("/")[0]).startswith("crew")


def convert_figure(spec: ParamSpec, number: float, unit: str,
                   context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One figure written in ``unit``, put into the unit ``spec`` declares by
    the base unit-conversion tool. Returns ``value`` (and ``conversion`` when
    the unit changed) or ``rejection``."""
    from .base.units import CONVERSION_CONTEXT, normalise_rate, parse_unit, pe_unit_convert

    shown = f"{written_number(number)} {unit}"
    declared, written = parse_unit(spec.unit), parse_unit(unit)
    if of_a_crew(unit) and not of_a_crew(spec.unit) and written is not None and declared is not None:
        return {"rejection": _unit_rejection(spec, shown, "crew_time", given_unit=unit)}
    if declared is not None and declared.dimension.split("/")[0] == "currency":
        # Money is written with a currency's code, in capitals or not. Any
        # other word on it ("bags", "ABC") is no currency and is refused.
        head, slash, below = normalise_rate(unit).partition("/")
        code = head.strip().upper()
        if code in CODES:
            unit = code + slash + below
            written = parse_unit(unit)
        elif code != "CURRENCY" and not normalise_rate(unit).startswith("/") and (
                written is None or written.dimension.split("/")[0] == "currency"):
            return {"rejection": _unit_rejection(spec, shown, "unknown_unit", given_unit=unit)}
    dimensionless = declared is not None and declared.dimension in _DIMENSIONLESS
    carries_measure = (
        declared is not None and declared.dimension == "count"
        and written is not None and written.dimension in _COUNTABLE_MEASURES
    )
    carries_rate_measure = (
        declared is not None and declared.dimension == "count/time"
        and written is not None
        and written.dimension.split("/", 1)[0] in _COUNTABLE_MEASURES
        and written.dimension.split("/", 1)[-1] == "time"
    )
    if carries_rate_measure:
        # A rate declared "count per day" carries the unit it is per
        # ("12 m2/crew-day", "12 m3/day"): the number is the rate, the
        # numerator names what is measured and the denominator is the time.
        # The time must be the declared one: output per hour is not output
        # per day until somebody says how many hours the day has. A crew-day
        # or a working day is a day.
        per = parse_unit(normalise_rate(unit).split("/", 1)[1])
        if per is None or not (per.scale == 1 / declared.scale or per.needs == ("hours_per_day",)):
            return {"rejection": _unit_rejection(spec, shown, "wrong_time", given_unit=unit)}
        return {"value": number,
                "conversion": {"parameter": spec.name, "value_in": number,
                               "from_unit": unit, "to_unit": unit, "value_out": number,
                               "note": "rate carries the stated unit"}}
    if declared is None or (dimensionless and (written is None or written.dimension
                                                in (declared.dimension, "fraction")
                                                or carries_measure)):
        # No unit of its own: a count, a ratio, a factor, or a figure in
        # whatever unit its companions use. The written number stands (an
        # unrecognised word after a count names what is counted); a count
        # that states a measurable unit ("1,200 m3", "350 m2") carries that
        # unit through so the answer keeps what was measured. A unit of a
        # non-measurable kind ("5 kN" for a count) is refused below. A
        # percentage only becomes a fraction for an input whose range is a
        # fraction.
        if carries_measure:
            return {"value": number,
                    "conversion": {"parameter": spec.name, "value_in": number,
                                   "from_unit": unit, "to_unit": unit, "value_out": number,
                                   "note": "count carries the stated unit"}}
        if (written is not None and written.dimension == "fraction"
                and spec.hi is not None and spec.hi <= 1):
            value = number * written.scale
            return {"value": value,
                    "conversion": {"parameter": spec.name, "value_in": number, "from_unit": unit,
                                   "to_unit": "fraction", "value_out": value, "note": ""}}
        if percent_whole_or_more(spec, number, written):
            return {"rejection": _unit_rejection(spec, shown, "percent_whole_or_more")}
        factor = percent_as_factor(spec, number, written)
        if factor is not None:
            # A percentage written with its sign on a factor of 1 or more (a
            # bulking or an uplift): 1 plus that share. Only the written sign
            # makes it a percentage; a bare number is held to the range as it is.
            return {"value": factor,
                    "conversion": {"parameter": spec.name, "value_in": number, "from_unit": unit,
                                   "to_unit": "factor", "value_out": factor,
                                   "note": "a percentage on a factor is 1 plus that share"}}
        if written is not None and written.dimension == "fraction":
            # A percentage on an input that is neither a share nor declared
            # a factor (a safety factor, a slenderness limit, a count): it has
            # no reading here, so it is refused by name, never read as the
            # bare number or as 1 plus a share.
            return {"rejection": _unit_rejection(spec, shown, "percent_not_read")}
        return {"value": number}
    if written is None:
        if unit.strip().lower() == spec.unit.strip().lower():
            return {"value": number}
        # "5,000 per day" for a currency-per-time input: the currency is
        # implied, as it is for a bare figure on a currency input. Only a
        # unit that then reads as the declared kind is taken; it begins with
        # currency, so only a currency-per input can match it.
        implied = parse_unit(f"currency {unit}")
        if implied is not None and implied.dimension == declared.dimension:
            return convert_figure(spec, number, implied.written, context)
        return {"rejection": _unit_rejection(spec, shown, "unknown_unit", given_unit=unit)}
    if written.dimension == "currency" and declared.dimension == "currency":
        return {"value": number}
    ctx = dict(context or {})
    if "/" in declared.dimension and written.dimension == declared.dimension:
        worked, src, dst, needs, used = _on_working_time(number, unit, spec.unit, ctx)
        if needs:
            return {"rejection": _unit_rejection(spec, shown, "needs_conversion_input", given_unit=unit, needs=needs)}
        if worked is not None:
            value = pe_unit_convert(worked, src, dst)["value_out"]
            on = " and ".join(f"{CONVERSION_CONTEXT[k]} {ctx[k]:g}" for k in used)
            if value == number:
                return {"value": value}
            return {"value": value,
                    "conversion": {"parameter": spec.name, "value_in": number, "from_unit": unit, "to_unit": spec.unit,
                                   "value_out": value, "note": f"on {on}" if on else ""}}
    out = pe_unit_convert(number, unit, spec.unit, **ctx)
    if "needs_input" in out:
        return {"rejection": _unit_rejection(spec, shown, "needs_conversion_input", given_unit=unit,
                                             needs=list(out["needs_input"]))}
    if "error" in out:
        return {"rejection": _unit_rejection(spec, shown, "wrong_unit", given_unit=unit,
                                             given_dimension=written.dimension,
                                             expected_dimension=declared.dimension)}
    value = out["value_out"]
    if written.scale == declared.scale and written.dimension == declared.dimension \
            and written.offset == declared.offset and not written.needs:
        return {"value": value}
    return {"value": value,
            "conversion": {"parameter": spec.name, "value_in": number, "from_unit": unit,
                           "to_unit": spec.unit, "value_out": value, "note": out.get("note", "")}}


def two_currencies(one: Any, other: Any) -> bool:
    """Both name a currency and not the same one: the unit table holds every currency at one scale, so putting one into
    the other would only change the name on the amount."""
    from .base.units import normalise_rate, parse_unit

    units = [parse_unit(u) for u in (one, other)]
    if any(u is None or u.dimension.split("/")[0] != "currency" for u in units):
        return False
    heads = {normalise_rate(u).split("/")[0].strip().upper() for u in (one, other)} - {"CURRENCY"}
    return len(heads) > 1


def _convert_to_sibling_unit(spec: ParamSpec, value: Any, values: Dict[str, Any],
                             context: Dict[str, Any]) -> Dict[str, Any]:
    """``value`` of an input whose unit is the value of its sibling input
    ``spec.unit_from``. Returns ``values`` (the inputs to update, with a
    ``conversion`` when the unit changed) or ``rejection``. A written unit
    is never dropped: it is converted into the sibling's unit, refused when
    it is another kind, or becomes the sibling's value when that is blank."""
    from .base.units import parse_unit

    parsed = value_and_unit(value)
    if parsed is None:
        return {"values": {}}
    number, unit = parsed
    sibling = values.get(spec.unit_from)
    sibling_unit = sibling.strip() if isinstance(sibling, str) else ""
    if sibling_unit in ("", "-"):
        return {"values": {spec.name: number, spec.unit_from: unit}}
    if unit.strip().lower() == sibling_unit.lower():
        return {"values": {spec.name: number}}
    if parse_unit(sibling_unit) is None:
        # The sibling names a unit the conversion tool does not know ("nr",
        # "item"): only the same written unit is that unit.
        return {"rejection": _unit_rejection(
            replace(spec, unit=sibling_unit), f"{written_number(number)} {unit}", "wrong_unit",
            given_unit=unit)}
    target = replace(spec, unit=sibling_unit)
    declared, written = parse_unit(sibling_unit), parse_unit(unit)
    if written is not None and (written.dimension != declared.dimension or two_currencies(unit, sibling_unit)):
        # Another kind of quantity than the sibling names (an area against a
        # count of "nr"): refused, not carried through as a count would be.
        return {"rejection": _unit_rejection(
            target, f"{written_number(number)} {unit}", "wrong_unit", given_unit=unit,
            given_dimension=written.dimension, expected_dimension=declared.dimension)}
    got = convert_figure(target, number, unit, context)
    if "rejection" in got:
        return got
    out = {"values": {spec.name: got["value"]}}
    if "conversion" in got:
        out["conversion"] = got["conversion"]
    return out


def convert_written_units(name: str, values: Dict[str, Any],
                          context: Optional[Dict[str, Any]] = None,
                          ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Every value supplied with a unit, converted to its input's declared
    unit. Returns the values, the conversions made, and a rejection for each
    unit that is not the same kind of quantity or needs a value not given.
    A rejected value is left as supplied, so it is not also reported missing."""
    spec = get(name)
    if spec is None:
        return dict(values), [], []
    params = parameters(spec)
    stated = conversion_context(values)
    out = dict(values)
    conversions: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for key, value in values.items():
        p = params.get(key)
        if p is None or p.kind not in NUMERIC_KINDS:
            continue
        # A context value being converted is not its own context.
        ctx = {k: v for k, v in {**stated, **(context or {})}.items() if k != key}
        if p.unit_from and p.kind != "series":
            got = _convert_to_sibling_unit(p, value, out, ctx)
            if "rejection" in got:
                rejected.append(got["rejection"])
                continue
            out.update(got["values"])
            if "conversion" in got:
                conversions.append(got["conversion"])
            continue
        items = value if p.kind == "series" and isinstance(value, (list, tuple)) else [value]
        converted: List[Any] = []
        failed = False
        for item in items:
            parsed = value_and_unit(item)
            if parsed is None:
                converted.append(item)
                continue
            got = convert_figure(p, parsed[0], parsed[1], ctx)
            if "rejection" in got:
                rejected.append(got["rejection"])
                failed = True
                break
            converted.append(got["value"])
            if "conversion" in got:
                conversions.append(got["conversion"])
        if failed:
            continue
        out[key] = converted if p.kind == "series" and isinstance(value, (list, tuple)) else converted[0]
    # Currency flows from the data: a money (or money-per-time) value carries
    # its currency in its unit ("SAR/day", "AED"). When the formula takes a
    # currency label and none was supplied, adopt the currency of the first
    # such value. Nothing is invented -- no currency anywhere stays absent.
    if "currency" in params and not str(values.get("currency") or "").strip():
        for ckey, cval in values.items():
            if params.get(ckey) is None:
                continue
            parsed = value_and_unit(cval)
            if parsed is None:
                continue
            head = parsed[1].split("/", 1)[0].strip().upper()
            if head in CODES:
                out["currency"] = head
                break
    return out, conversions, rejected


def check_inputs(name: str, values: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Supplied ``values`` for formula ``name`` held to each input's declared
    type and range. Returns the values as the formula receives them and one
    rejection per value that cannot be run."""
    spec = get(name)
    if spec is None:
        return dict(values), []
    params = parameters(spec)
    out = dict(values)
    rejected: List[Dict[str, Any]] = []
    for key, value in list(out.items()):
        p = params.get(key)
        if p is None or value is None:
            continue
        if p.kind == "flag":
            if isinstance(value, bool):
                continue
            token = str(value).strip().lower()
            if token in _YES or token in _NO:
                out[key] = token in _YES
            else:
                rejected.append(_rejection(p, value, "not_yes_no"))
            continue
        if p.kind == "series":
            items = value if isinstance(value, (list, tuple)) else [value]
            numbers = [_number(v) for v in items]
            if not items:
                rejected.append(_rejection(p, value, "empty"))
            elif any(n is None for n in numbers):
                rejected.append(_rejection(p, value, "not_a_number"))
            elif not all(_in_range(p, n) for n in numbers):
                rejected.append(_rejection(p, value, "out_of_range"))
            continue
        if p.kind not in ("number", "integer"):
            continue
        number = _number(value)
        if number is None:
            rejected.append(_rejection(p, value, "not_a_number"))
            continue
        if p.kind == "integer":
            if not number.is_integer():
                rejected.append(_rejection(p, value, "not_whole"))
                continue
            out[key] = int(number)
        if not _in_range(p, number):
            row = _rejection(p, value, "out_of_range")
            hint = scale_hint(p, number)
            if hint:
                row["scale"] = hint
            percent = factor_hint(p, number)
            if percent:
                row["percent"] = percent
            rejected.append(row)
    return out, rejected


@dataclass(frozen=True)
class Accepted:
    """One input as the formula receives it, with the unit it is held in
    ("" for an input that carries none: an option, a flag, a date)."""
    value: Any
    unit: str = ""


@dataclass(frozen=True)
class Refused:
    """One input the formula does not run on: the reason by its code and the
    whole refusal row (label, declared unit, the value as written, range)."""
    reason: str
    row: Dict[str, Any]


@dataclass(frozen=True)
class Inputs:
    """What ``normalise_inputs`` returns: every supplied input either
    ``Accepted`` or ``Refused``, and the unit conversions made. Never a bare
    number: a caller reads ``values()`` to run and ``refusals()`` to refuse."""
    held: Dict[str, Any]
    conversions: Tuple[Dict[str, Any], ...] = ()

    def values(self) -> Dict[str, Any]:
        """Every supplied input as the formula would receive it. A refused
        value stays as it was written, so it is not also reported missing."""
        return {k: (h.value if isinstance(h, Accepted) else h.row.get("supplied"))
                for k, h in self.held.items()}

    def refusals(self) -> List[Dict[str, Any]]:
        return [{k: v for k, v in h.row.items() if k != "supplied"}
                for h in self.held.values() if isinstance(h, Refused)]


def _carried_units(params: Dict[str, ParamSpec], values: Dict[str, Any]) -> Dict[str, Any]:
    """A figure written with its unit, given to an input that is a bare
    number with its unit declared beside it (``<input>_unit``): the number
    goes to the input and the unit it was written with goes beside it. The
    written unit is the figure's own, so it stands over one typed beside it."""
    out = dict(values)
    for key, value in values.items():
        beside = unit_beside(params, key)
        parsed = value_and_unit(value) if beside else None
        if parsed is not None:
            out[key], out[beside] = parsed
    return out


def unit_beside(params: Dict[str, ParamSpec], key: str) -> str:
    """The input that holds ``key``'s unit beside it (``<key>_unit``), when
    ``key`` is declared a bare number and that input is declared; else "".
    An input declared in a unit of its own is converted into that unit, and
    one that names its unit's input itself (``unit_from``) is read by that
    rule; neither is this."""
    from .base.units import parse_unit

    p, beside = params.get(key), f"{key}_unit"
    if p is None or p.kind not in ("number", "integer") or p.unit_from or beside not in params:
        return ""
    declared = parse_unit(p.unit)
    return beside if declared is not None and declared.dimension in _DIMENSIONLESS else ""


def _rates_of_a_stated_count(params: Dict[str, ParamSpec], values: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """A figure written per a measure ("4,300 AED/m") given to an input
    declared without that measure (a price), when the same call states its
    count in exactly that measure ("850 m"): the figure is the rate of
    that count, so it is taken in the unit above the line and the reading is
    recorded. Per any other measure than the count's (per m2 against a count
    in m), per a measure when no count states one, or when two counts could
    be meant, nothing is read here and the unit check refuses it whole: the
    measure under the line is never dropped."""
    from .base.units import normalise_rate, parse_unit

    counts = []
    for key, value in values.items():
        p = params.get(key)
        declared = parse_unit(p.unit) if p is not None and p.kind in ("number", "integer") else None
        parsed = value_and_unit(value) if declared is not None and declared.dimension == "count" else None
        unit = parse_unit(parsed[1]) if parsed else None
        if unit is not None and unit.dimension in _COUNTABLE_MEASURES and not unit.needs:
            counts.append((key, unit))
    out = dict(values)
    readings: List[Dict[str, Any]] = []
    if len(counts) != 1:
        return out, readings
    count_key, count_unit = counts[0]
    for key, value in values.items():
        p = params.get(key)
        if p is None or key == count_key or p.kind not in ("number", "integer"):
            continue
        declared, parsed = parse_unit(p.unit), value_and_unit(value)
        base = declared.dimension.removesuffix("/count") if declared is not None else "/"
        if parsed is None or "/" in base:
            continue
        number, unit = parsed
        above, slash, below = normalise_rate(unit).partition("/")
        per, top = parse_unit(below) if slash and "/" not in below else None, parse_unit(above)
        if (per is None or top is None or top.dimension != base
                or per.dimension != count_unit.dimension or per.scale != count_unit.scale or per.needs):
            continue
        out[key] = {"value": number, "unit": above.strip() + ("/nr" if declared.dimension != base else "")}
        readings.append({"parameter": key, "value_in": number, "from_unit": unit,
                         "to_unit": above.strip(), "value_out": number,
                         "note": f"a rate of the {params[count_key].label or count_key}, stated in {below.strip()}"})
    return out, readings


def _counts_in_a_named_unit(params: Dict[str, ParamSpec], values: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """A count written with a unit ("30 days") when another input of the
    same call names that very unit as text (a period unit of "day"): the
    call itself says what the count is a count of, so the number stands.
    A count written in any other unit than the one named is left for the
    unit check, which refuses it."""
    from .base.units import parse_unit

    named = [unit for key, value in values.items()
             if isinstance(value, str) and key in params and params[key].kind == "text"
             and (unit := parse_unit(value)) is not None]
    out = dict(values)
    readings: List[Dict[str, Any]] = []
    for key, value in values.items():
        p = params.get(key)
        declared = parse_unit(p.unit) if p is not None and p.kind in ("number", "integer") else None
        parsed = value_and_unit(value) if declared is not None and declared.dimension == "count" else None
        unit = parse_unit(parsed[1]) if parsed else None
        if unit is None or unit.dimension == "count" or unit.dimension in _COUNTABLE_MEASURES:
            continue
        if any(n.dimension == unit.dimension and n.scale == unit.scale and n.offset == unit.offset
               for n in named):
            out[key] = parsed[0]
            readings.append({"parameter": key, "value_in": parsed[0], "from_unit": parsed[1],
                             "to_unit": parsed[1], "value_out": parsed[0],
                             "note": "a count of the unit the call names"})
    return out, readings


def _figures_written_as_text(params: Dict[str, ParamSpec], values: Dict[str, Any]) -> Dict[str, Any]:
    """A bare figure written as text ("0.25", "1,250") for a numeric input,
    as its number: one reading for every caller, so a figure typed in
    quotes is the same figure. Text that is not a figure stays as written
    and is refused by the type check."""
    def read(value: Any) -> Any:
        # Only a figure written whole in the registry's own number grammar
        # (its thousands in threes): "12,5" is not one and stays text.
        if isinstance(value, str) and _WHOLE_FIGURE_RE.match(value):
            number = figure_value(value)
            return value if number is None else number
        return value

    out = dict(values)
    for key, value in values.items():
        p = params.get(key)
        if p is None or p.kind not in NUMERIC_KINDS:
            continue
        if p.kind == "series" and isinstance(value, (list, tuple)):
            out[key] = [read(v) for v in value]
        else:
            out[key] = read(value)
    return out

_WHOLE_FIGURE_RE = re.compile(rf"^\s*{SIGNED_NUMBER}\s*$")


def wrong_convention(name: str, key: str, value: Any) -> Dict[str, Any]:
    """The refusal row for ``key``, an input name in a convention formula
    ``name`` does not take: the formula's own message names the right form."""
    spec = get(name)
    message = spec.refuses.get(key, "") if spec is not None else ""
    return {"parameter": key, "label": key.replace("_", " "), "unit": "", "value": value,
            "reason": "wrong_convention", "lo": None, "hi": None, "kind": "",
            "above_lo": False, "message": message, "supplied": value}


def normalise_inputs(name: str, values: Dict[str, Any],
                     context: Optional[Dict[str, Any]] = None) -> Inputs:
    """The one reading of a formula's supplied inputs, for every caller (the
    calculator called directly and a working-sheet step): each value comes
    back ``Accepted`` -- in the input's declared unit, held to its type and
    range -- or ``Refused`` with the reason. In order:

    * a figure written with its unit, for a bare number whose unit is
      declared beside it, is split into the two;
    * a rate written per the measure the call's count is stated in is read
      as that count's rate;
    * every written unit is converted to the declared one or refused
      (``convert_written_units``);
    * every value is held to its declared type and range (``check_inputs``).
    """
    spec = get(name)
    if spec is None:
        return Inputs({k: Accepted(v) for k, v in values.items()})
    params = parameters(spec)
    work: Dict[str, Any] = {}
    refused: Dict[str, Refused] = {}
    for key, value in values.items():
        if key in spec.refuses:
            refused[key] = Refused("wrong_convention", wrong_convention(name, key, value))
            continue
        work[key] = value
    work = _carried_units(params, work)
    work, readings = _rates_of_a_stated_count(params, work)
    work, named = _counts_in_a_named_unit(params, work)
    work, conversions, unit_rejected = convert_written_units(name, work, context)
    conversions = readings + named + conversions
    work = _figures_written_as_text(params, work)
    work, rejected = check_inputs(name, work)
    for row in unit_rejected + rejected:
        key = row["parameter"]
        if key not in refused:
            refused[key] = Refused(str(row.get("reason") or ""), {**row, "supplied": work.get(key)})
    held: Dict[str, Any] = {}
    for key, value in work.items():
        p = params.get(key)
        beside = work.get(f"{key}_unit") if f"{key}_unit" in params else None
        unit = (str(beside).strip() if isinstance(beside, str) and beside.strip()
                else (p.unit if p is not None and p.kind in NUMERIC_KINDS and p.unit != "-" else ""))
        held[key] = refused.get(key) or Accepted(value, unit)
    for key, refusal in refused.items():
        held.setdefault(key, refusal)  # refused before any reading: never read further
    return Inputs(held, tuple(conversions))

#: Magnitude words a figure may carry. The bare letter "m" is not one: it is
#: a metre.
_MAGNITUDE = {"thousand": 1e3, "k": 1e3, "million": 1e6, "mn": 1e6, "mio": 1e6,
              "billion": 1e9, "bn": 1e9}

_MAGNITUDE_RE = re.compile(
    r"^(?P<pre>\s*(?:[A-Za-z]{3}|[$€£¥])?\s*)(?P<num>" + SIGNED_NUMBER + r")\s*"
    r"(?P<mag>" + "|".join(sorted(_MAGNITUDE, key=len, reverse=True)) + r")\b(?P<post>.*)$",
    re.IGNORECASE)


def _with_magnitude(value: Any) -> Any:
    """"2 million" -> 2000000; "SAR 1.5 bn" -> "SAR 1500000000". Anything else unchanged."""
    if not isinstance(value, str):
        return value
    m = _MAGNITUDE_RE.match(value)
    if not m:
        return value
    number = scaled_figure(m.group("num"), _MAGNITUDE[m.group("mag").lower()])
    if number is None:
        # No finite figure ("1e400 million"), or a product a float cannot
        # show digit for digit once scaled: left as written, so it is read
        # or refused as written.
        return value
    shown = int(number) if number.is_integer() else number
    pre, post = m.group("pre").strip(), m.group("post").strip()
    return shown if not pre and not post else " ".join(x for x in (pre, str(shown), post) if x)


def unapplied_magnitude(value: Any) -> bool:
    """True for text whose magnitude word ``_with_magnitude`` leaves on its
    figure because the product cannot be shown ("1e305 billion",
    "SAR 9007199254740993 thousand"): a reader that took the figure and
    dropped the word would read a size the user did not write, so every
    reader refuses it instead. Whether the word was left is decided by
    ``scaled_figure``, the same call that applies it, so the two cannot
    disagree: a word it can apply ("3 k"), or the same letters read as a
    unit ("32 mn" on a force), is not left unapplied."""
    if not isinstance(value, str):
        return False
    m = _MAGNITUDE_RE.match(value)
    return m is not None and scaled_figure(m.group("num"), _MAGNITUDE[m.group("mag").lower()]) is None

_AMOUNT_UNITS = frozenset({"", "-", "currency", "count", "ratio", "factor", "no", "nr"})


def _norm_unit(unit: str) -> str:
    return (unit or "").strip().lower()
