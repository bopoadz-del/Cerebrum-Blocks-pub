"""Run one formula by its name: read the inputs, refuse what cannot be run, give the figures with their units.

Nothing is guessed. A name that is not held is refused and the nearest names are offered; an input that is missing,
of the wrong kind or out of its range is refused by the words a person reads for it; a default, a constant or a unit
conversion the run used is listed beside the result, and so is an input that was given and not used. The figures are
worked on the decimals as they are written and rounded half up (see ``exact``).
"""

from __future__ import annotations

import difflib
import math
import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

from .base.concrete import _CONCRETE_SHAPE_DIMENSIONS, _CONCRETE_SHAPE_WORDS
from .base.units import CONVERSION_CONTEXT, normalise_rate, parse_unit, unit_key
from .currencies import CODES
from .exact import Exact, as_plain, worked_exactly
from .onecall import NotOneCall, one_call, plain_name
from .registry import (
    _AMOUNT_UNITS,
    _PAST_FLOAT,
    NUMERIC_KINDS,
    SIGNED_NUMBER,
    FormulaSpec,
    ParamSpec,
    _range_words,
    _with_magnitude,
    all_specs,
    get,
    normalise_inputs,
    of_a_crew,
    parameters,
    recording_constants,
    two_currencies,
    value_and_unit,
    written_method,
    written_number,
)

#: Names this block answered to before: the formula that is the same one, its inputs' old names, and what the old name
#: gave as its one answer (an output, or several under their old names).
ALIASES: dict[str, tuple[str, dict[str, str], str | dict[str, str]]] = {
    "concrete_volume_column": (
        "concrete_volume",
        {"width_m": "length_m", "depth_m": "width_m", "height_m": "thickness_m", "count": "quantity"},
        "volume_m3",
    ),
    "concrete_volume_slab": (
        "concrete_volume",
        {"length_m": "length_m", "width_m": "width_m", "thickness_m": "thickness_m"},
        "volume_m3",
    ),
    "rebar_weight": ("rebar_weight", {"diameter_mm": "bar_diameter_mm", "length_m": "total_length_m"}, "total_mass_kg"),
    "earned_value": (
        "calculate_evm",
        {"bac": "bac", "pv": "pv", "ev": "ev", "ac": "ac"},
        {"spi": "SPI", "cpi": "CPI", "eac": "EAC", "vac": "VAC"},
    ),
}

#: Names this block answered to before and holds no more, with the way to the same figure.
GONE = {
    "formwork_area_wall": "multiply the wall's length by its height with arithmetic_step, then by the number of faces",
    "paint_area": "multiply the perimeter by the height with arithmetic_step, then subtract the openings",
    "steel_beam_weight": "multiply the mass per metre (kg/m) by the length (m) with arithmetic_step, then by the number of beams",
    "brick_count": "divide the wall's area by the area one brick takes with its joints, with arithmetic_step",
    "concrete_cost": "take the volume with its waste percent from concrete_volume, then the cost from unit_cost_total",
    "carbon_concrete": "its emission factors had no source; multiply the mass by the factor of the supplier's declaration with arithmetic_step",
}

#: The unit of an output the formula gives as a number and declares without one. "count" is whatever the inputs count.
_UNITS = {
    ("calculate_evm", key): "currency" for key in ("BAC", "BCWP", "EV", "BCWS", "PV", "ACWP", "AC", "EAC", "ETC", "VAC", "CV", "SV")
} | {
    ("roi_calculator", "net_profit"): "currency",
    ("concrete_mix_proportions", "wet_volume"): "m3",
    ("concrete_mix_proportions", "dry_volume"): "m3",
    ("concrete_mix_proportions", "cement_volume"): "m3",
    ("concrete_mix_proportions", "sand_volume"): "m3",
    ("concrete_mix_proportions", "aggregate_volume"): "m3",
    ("resource_line_cost", "quantity"): "count",
    ("rebar_weight", "metres_run"): "m",
    ("rebar_by_area", "bars_per_m"): "1/m",
    ("cost_per_area", "cost_per_area"): "currency/{area_unit}",
    ("interim_payment_to_date", "previously_certified"): "currency",
    ("break_even_point", "break_even_units"): "count",
    ("break_even_point", "units_to_cover_fixed_costs"): "count",
    ("break_even_point", "profit_at_expected"): "currency",
    ("break_even_point", "margin_of_safety_units"): "count",
    ("break_even_point", "margin_of_safety_percent"): "%",
    ("crane_cost_estimate", "duration_months"): "month",
    ("crane_cost_estimate", "crane_capacity_tons"): "t",
    ("mobilization_cost_estimate", "duration_months"): "month",
}

#: Two names a formula takes for one figure. Both may be given when they say the same.
_ONE_FIGURE = {"calculate_evm": (("pv", "bcws"), ("ev", "bcwp"), ("ac", "acwp"))}

_ONE_MIX = "the content of one normal-weight mix, not of the mix this work uses"
_STEEL = "the usual density of carbon steel"
#: What a formula takes for granted when nobody says otherwise: (formula, input) -> what it is. An input the formula has
#: stands under its own name; the rest say in ``change`` where the figure can be had.
_ASSUMED = {
    ("diaphragm_wall_panel_volume", "waste_factor"): "concrete placed over the neat panel volume; no source is given for it",
    ("cost_buildup_concrete", "aggregate_kg_m3"): f"combined aggregate per m3: {_ONE_MIX}",
    ("cost_buildup_concrete", "water_l_m3"): f"mixing water per m3: {_ONE_MIX}",
    ("concrete_mix_proportions", "dry_volume_factor"): "dry volume over wet volume: the usual allowance for the voids of a dry mix",
    ("rebar_weight", "density_kg_m3"): _STEEL,
    ("rebar_by_area", "density_kg_m3"): _STEEL,
    ("tolerance_check", "tolerance_minus"): "the minus tolerance is taken equal to the plus tolerance",
    ("interim_payment_to_date", "retention_limit"): "no limit on the retention is applied; the contract sets it",
}
_NO_LIMIT = {
    "name": "retention_limit", "value": None, "meaning": "no limit on the retention is applied; the contract sets it",
    "change": "use interim_payment_to_date with retention_limit",
}
_ASSUMED_BY_THE_METHOD = {
    "calculate_interim_payment": lambda result: _NO_LIMIT,
    "calculate_payment": lambda result: _NO_LIMIT,
    "calculate_evm": lambda result: None if result.get("EAC") is None else {
        "name": "EAC", "value": "BAC / CPI", "meaning": "the rest of the work is taken to cost what the work so far has cost",
        "change": "for another forecast, add the estimate of the remaining work to AC with arithmetic_step"},
}

#: What a formula says in a code, in words.
_CODES_IN_WORDS = {
    "not_a_date": "a date must be a real calendar day written year-month-day, such as 2041-03-10, and the answer must be one too",
    "not_whole": "the period count must be a whole number",
    "unknown_unit": "the period unit must be day, week, month or year",
    "both_given": "give an end date or a period, not both",
    "neither_given": "give an end date, or a period count with its unit",
}


def _refused(reason: str, **more: Any) -> dict[str, Any]:
    return {"status": "error", "error": reason, **more}


def _form(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _names() -> dict[str, str]:
    """Every way a formula is called (its name, its display name, an old name) -> the name to run."""
    out = {_form(s.display_name): s.name for s in all_specs()}
    out.update({_form(old): old for old in ALIASES})
    out.update({_form(s.name): s.name for s in all_specs()})
    return out


def nearest(name: str, most: int = 5) -> list[str]:
    """The held names closest to ``name``, to offer to whoever asked; none is run."""
    names, asked = _names(), _form(name)
    words = {w for w in re.findall(r"[a-z]+", name.lower()) if len(w) > 3}
    shared = sorted(
        ((len(words & set(re.findall(r"[a-z]+", f"{s.name} {s.display_name}".lower().replace("_", " ")))), s.name) for s in all_specs()),
        key=lambda row: (-row[0], row[1]),
    )
    close = [names[form] for form in difflib.get_close_matches(asked, names, n=most, cutoff=0.6)]
    return list(dict.fromkeys(close + [n for hits, n in shared if hits]))[:most]


def _label(key: str, p: ParamSpec | None) -> str:
    return f"{p.label} ({key})" if p is not None and p.label else key


def _in_words(row: dict[str, Any], p: ParamSpec | None) -> str:
    """One refused input, said so that it can be put right."""
    what, unit, reason = _label(row["parameter"], p), row["unit"], row["reason"]
    given = row["value"]
    shown = written_number(given) if isinstance(given, (int, float)) and not isinstance(given, bool) else f"{str(given)[:60]!r}"
    needs = "a plain number" if unit in ("", "-", "ratio", "count", "nr", "factor") else "an amount of money" if unit == "currency" else f"a figure in {unit}"
    if reason == "wrong_convention":
        return row["message"]
    if reason == "out_of_range":
        text = f"{what} is {shown}, outside {_range_words(row['lo'], row['hi'], unit, row['above_lo'])}"
        if row.get("scale"):
            text += f"; if the figure is in {row['scale']['unit']}, write that unit with it"
        if row.get("percent"):
            text += f"; for a percentage write {row['percent']['written']}, which is {written_number(row['percent']['factor'])}"
        return text
    if reason == "needs_conversion_input":
        return f"{what} is {shown}: to put it in {unit}, give also {' and '.join(f'{CONVERSION_CONTEXT[k]} ({k})' for k in row['needs'])}"
    return f"{what} is {shown}: " + {
        "not_a_number": f"it needs {needs}",
        "not_whole": "it needs a whole number",
        "empty": "the list is empty",
        "not_yes_no": "it needs yes or no",
        "wrong_time": f"it needs a rate in {unit}, and that is per another time",
        "percent_whole_or_more": "it is a factor, and 100% or more can be read two ways; write the factor itself",
        "percent_not_read": "it is not a percentage; write the plain number",
        "crew_time": f"that is the time of a whole crew; write the figure in {unit}, for the number of people in the crew",
    }.get(reason, f"that unit is not one it takes; it needs {needs}")


def _too_large(value: Any) -> bool:
    """A figure past what a float holds, wherever in the value it stands."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) >= _PAST_FLOAT
    if isinstance(value, Decimal):
        return value.is_finite() and value.copy_abs() >= _PAST_FLOAT
    if isinstance(value, str):
        figure = _FIRST_FIGURE.match(value)
        return figure is not None and math.isinf(float(figure[1].replace(",", "")))
    if isinstance(value, dict):
        value = list(value.values())
    return isinstance(value, (list, tuple)) and any(_too_large(item) for item in value)


_FIRST_FIGURE = re.compile(rf"\s*(?:[A-Za-z]{{3}}\s*)?({SIGNED_NUMBER})")


def _clean(value: Any) -> Any:
    """What nobody filled in is not given; a decimal is the figure it writes."""
    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()[:10]
    return [str(v) if isinstance(v, Decimal) else v for v in value] if isinstance(value, (list, tuple)) else value


def _is_money(unit: str) -> bool:
    return unit.split("/")[0].strip() == "currency"


def _currency(params: dict[str, ParamSpec], values: dict[str, Any], stated: Any) -> tuple[str | None, str | None]:
    """(the one currency the amounts are in, or None when none is written; why it cannot be run)."""
    found = set()
    if stated is not None:
        if not isinstance(stated, str) or stated.strip().upper() not in CODES:
            return None, f"currency is {stated!r}: it needs a currency's three-letter code"
        found.add(stated.strip().upper())
    for key, value in values.items():
        if key in params and _is_money(params[key].unit):
            for item in value if isinstance(value, list) else [value]:
                written = value_and_unit(item)
                head = normalise_rate(written[1]).split("/")[0].strip().upper() if written else ""
                found |= {head} & CODES
    if len(found) > 1:
        return None, f"the amounts are in different currencies ({', '.join(sorted(found))}) and no exchange rate is given"
    return (found.pop() if found else None), None


def _counted_in(params: dict[str, ParamSpec], values: dict[str, Any]) -> tuple[str | None, str | None]:
    """(the measure the call's quantities are written in, if any; why they cannot go together)."""
    seen: dict[tuple[str, float], tuple[str, str]] = {}
    for key, value in values.items():
        p = params.get(key)
        declared = parse_unit(p.unit) if p is not None else None
        written = value_and_unit(value) if declared is not None and declared.dimension in ("count", "count/time") else None
        beside = values.get(f"{key}_unit") if declared is not None and declared.dimension == "count" else None
        for text in (written[1] if written else "", beside or ""):
            unit = normalise_rate(text).split("/")[0].strip()
            measure = parse_unit(unit) if unit else None
            if measure is not None and measure.dimension != "count":
                seen.setdefault((measure.dimension, measure.scale), (unit, _label(key, p)))
    if len(seen) > 1:
        return None, "the quantities are in different units: " + ", ".join(f"{what} in {unit}" for unit, what in seen.values())
    return next(iter(seen.values()))[0] if seen else None, None


def _unit_of(spec: FormulaSpec, key: str, result: dict[str, Any], currency: str | None, counted: str | None) -> str:
    unit = _UNITS.get((spec.name, key)) or spec.outputs.get(key) or ""
    if unit in ("", "-"):  # a unit the run itself works out stands beside its figure
        unit = str(result.get(f"{key}_unit") or "").strip()
    if unit in ("", "-"):
        return ""
    unit = unit.format_map(result)
    if currency and _is_money(unit):
        unit = currency + unit[len("currency"):]
    if counted:
        unit = counted if unit == "count" else unit.replace("output/", f"{counted}/")
    return unit


def calculate(name: Any, inputs: Any = None) -> dict[str, Any]:
    """Run the formula ``name`` on ``inputs``: a figure, or a figure with its unit (``"20 ft"``, ``"350 SAR/m3"``).

    ``status`` is ``success`` with ``result``, ``units`` and all the run used, or ``error`` with the reason in words.
    """
    if not isinstance(name, str) or not name.strip():
        return _refused("name the formula to run; ask for the list to see what is held")
    if inputs is not None and not isinstance(inputs, dict):
        return _refused("the inputs must be given by name, such as {\"length_m\": 10}")
    past = [str(k)[:60] for k, v in (inputs or {}).items() if _too_large(v)]
    if past:
        return _refused(f"{', '.join(past)}: the number is too large to work with")
    asked = name.strip()
    if _form(asked) in {_form(old) for old in GONE}:
        way = next(way for old, way in GONE.items() if _form(old) == _form(asked))
        return _refused(f"{asked} is no longer held: {way}")
    known = _names().get(_form(asked))
    if known is None:
        near = nearest(asked)
        return _refused(f"no formula is named {asked[:80]!r}" + (f"; the nearest are {', '.join(near)}" if near else ""), nearest=near)
    names = [parameters(s) for s in (get(known), get(ALIASES[known][0]) if known in ALIASES else None) if s is not None]
    words = {*(k for held in names for k in held), *(ALIASES[known][1] if known in ALIASES else ()), *CONVERSION_CONTEXT, "currency"}
    try:  # each name as it is written in the formula; what the formula does not have keeps its own
        given = _as_named(inputs or {}, words)
    except NotOneCall as exc:
        return _refused(str(exc))
    given = {k: _clean(v) for k, v in given.items()}
    given = {k: v for k, v in given.items() if v is not None}

    target, renamed, headline = known, {}, None
    if known in ALIASES and (get(known) is None or set(given) & set(ALIASES[known][1])):
        target, renamed, headline = ALIASES[known]
    spec = get(target)
    params = parameters(spec)
    if renamed:
        clash = [new for old, new in renamed.items() if old in given and new in given and new not in renamed]
        if clash:
            return _refused(f"{', '.join(clash)} is given twice, under its old name and its new one")
        given = {renamed.get(k, k): v for k, v in given.items()}

    context_params = parameters(get("pe_unit_convert"))
    takes_money = any(_is_money(p.unit) for p in params.values())
    written = any(value_and_unit(v) for v in given.values())
    allowed = set(params) | set(spec.refuses) | (set(CONVERSION_CONTEXT) if written else set()) | ({"currency"} if takes_money else set())
    unknown = [k for k in given if k not in allowed]
    if unknown:
        return _refused(f"{spec.name} takes no {', '.join(unknown)}; it takes {', '.join(params)}", formula_key=spec.name, inputs=list(params))
    for key in _amounts(params, given):
        given[key] = _with_magnitude(given[key])

    currency, why = _currency(params, given, given.get("currency") if takes_money else None)
    counted, mixed = (None, None) if why else _counted_in(params, given)
    if why or mixed:
        return _refused(f"{spec.display_name}: {why or mixed}", formula_key=spec.name)
    if "currency" in params and currency:
        given["currency"] = currency

    problems = _units_beside(params, given)
    # a working day or a crew-day needs these; they are held to the same ranges as in the unit converter
    for key in CONVERSION_CONTEXT:
        if key in given and key not in params:
            _, rows = _read("pe_unit_convert", {key: given[key]})
            problems += [_in_words(r, context_params[key]) for r in rows]
    read, rows = _read(spec.name, given)
    problems += [_in_words(r, params.get(r["parameter"])) for r in rows]
    values = {k: v for k, v in read.values().items() if k in params}
    for done in read.conversions:  # the figure is in the declared unit now, and so its label says
        if f"{done['parameter']}_unit" in values and params[done["parameter"]].unit not in ("count", "ratio"):
            values[f"{done['parameter']}_unit"] = done["to_unit"]
    missing = [k for k, p in params.items() if p.required and values.get(k) is None]
    missing += [group[0] for group in spec.required_groups if not any(values.get(k) is not None for k in group)]
    problems += [f"{_label(one, params[one])} is {written_number(values[one])} and {_label(other, params[other])} is "
                 f"{written_number(values[other])}: they are two names of one figure"
                 for one, other in _ONE_FIGURE.get(spec.name, ()) if not problems and None not in (values.get(one), values.get(other))
                 and values[one] != values[other]]
    if not problems and not missing:
        problems = _AT_ODDS[spec.name](values) if spec.name in _AT_ODDS else []
    if spec.name == "pe_unit_convert" and not problems and not missing:
        problems = [why] if (why := _worked_rate(values["from_unit"], values["to_unit"])) else []
    if problems or missing:
        if missing:
            problems.append("not given: " + ", ".join(_wanted(k, params, spec) for k in missing))
        return _refused(f"{spec.display_name}: " + "; ".join(problems), formula_key=spec.name, missing=missing)
    return _run(spec, params, values, read, asked, known, headline, currency, counted, given)


def _more_than_the_budget(values: dict[str, Any]) -> list[str]:
    """The budget at completion is for all the work: no part of it, earned or planned, is worth more. Past it the
    forecast (BAC / CPI) comes out below what is already spent."""
    whole = values.get("bac")
    if whole is None:
        return []
    return [f"{what} ({key}) is {written_number(values[key])}, more than the budget at completion (bac) of {written_number(whole)}: "
            "check both, or give the budget with the added work in it"
            for what, keys in (("earned value", ("ev", "bcwp")), ("planned value", ("pv", "bcws")))
            for key in keys if values.get(key) is not None and values[key] > whole]


#: Inputs that are each in range and cannot be true together: formula -> what is wrong, in words.
_AT_ODDS: dict[str, Callable[[dict[str, Any]], list[str]]] = {"calculate_evm": _more_than_the_budget}


def _sizes_of_another_shape(values: dict[str, Any], result: dict[str, Any]) -> dict[str, str]:
    """The sizes given that the shape worked has not. A height and a depth may be repeated as a thickness: that is the
    same figure, not a second one."""
    shape = result["shape"]
    used, standing = _CONCRETE_SHAPE_DIMENSIONS[shape], {"thickness_m", "height_m", "depth_m"}
    repeated = {values.get(k) for k in standing & set(used)}
    return {k: f"{_CONCRETE_SHAPE_WORDS[shape]} has no such size" for sizes in _CONCRETE_SHAPE_DIMENSIONS.values() for k in sizes
            if values.get(k) and k not in used and not (k in standing and values[k] in repeated)}


def _budget_given_twice(values: dict[str, Any], result: dict[str, Any]) -> dict[str, str]:
    if values.get("budget_manhours_per_unit") is None:
        return {}
    why = "the budget man-hours for one unit are given, and those are used"
    if values.get("budget_hours") is not None and values.get("budget_quantity"):
        why += f"; budget hours over budget quantity would be {written_number(values['budget_hours'] / values['budget_quantity'])}"
    return {k: why for k in ("budget_hours", "budget_quantity") if values.get(k) is not None}


def _of_what_is_left_out(which: dict[str, tuple[str, ...]]) -> Callable[[dict[str, Any], dict[str, Any]], dict[str, str]]:
    return lambda values, result: {k: f"{switch} is no" for switch, keys in which.items() if values.get(switch) is False
                                   for k in keys if values.get(k) is not None}


#: The inputs of a run that were given and have no part in its figures: formula -> input -> why.
_NOT_USED: dict[str, Callable[[dict[str, Any], dict[str, Any]], dict[str, str]]] = {
    "concrete_volume": _sizes_of_another_shape,
    "labour_productivity_report_line": _budget_given_twice,
    "crane_cost_estimate": _of_what_is_left_out({"include_operator": ("operator_rate_per_month",), "include_riggers": ("riggers_rate_per_month",)}),
    "mobilization_cost_estimate": _of_what_is_left_out({
        "include_offices": ("office_rate_per_person_month", "office_setup_cost"),
        "include_camp": ("camp_rate_per_person_month", "camp_setup_cost"),
        "include_transport": ("transport_rate_per_person_month",),
        "include_safety_medical": ("safety_medical_rate_per_person_month", "safety_setup_cost"),
        "include_it": ("it_rate_per_person_month",),
        "include_warehouse_equipment": ("warehouse_equipment_cost",),
        "include_demobilization": ("demobilization_cost",),
    }),
    "interior_finishes_takeoff": lambda values, result: {} if values["doors_per_room"] else {
        k: "there are no doors" for k in ("door_width_m", "door_height_m") if values.get(k)},
}


def _assumed(spec: FormulaSpec, params: dict[str, ParamSpec], values: dict[str, Any], result: dict[str, Any]) -> list[dict[str, Any]]:
    """What the run took for granted, each with how to change it."""
    rows = []
    for (name, key), meaning in _ASSUMED.items():
        if name == spec.name and values.get(key) is None:
            rows.append({"name": key, "value": params[key].default, "unit": params[key].unit, "meaning": meaning, "change": f"give {key}"})
    by_method = _ASSUMED_BY_THE_METHOD.get(spec.name, lambda result: None)(result)
    return rows + ([by_method] if by_method else [])


def _units_beside(params: dict[str, ParamSpec], given: dict[str, Any]) -> list[str]:
    """What is wrong with the words of the call: text that is no text, and a unit named beside a figure that is
    another kind of unit, or another one than is written with the figure."""
    out = [f"{_label(k, p)} is {str(given[k])[:60]!r}: it needs words"
           for k, p in params.items() if p.kind == "text" and k in given and not isinstance(given[k], str)]
    for key, p in params.items():
        beside = given.get(f"{key}_unit")
        if p.kind not in NUMERIC_KINDS or not isinstance(beside, str) or f"{key}_unit" not in params:
            continue
        declared, named, written = parse_unit(p.unit), parse_unit(beside), value_and_unit(given.get(key))
        if declared is not None and declared.dimension not in ("count", "ratio"):
            in_figure = parse_unit(written[1]) if written else None
            if named is None or named.dimension != declared.dimension:
                out.append(f"{_label(f'{key}_unit', params[f'{key}_unit'])} is {beside!r}: it needs a unit like {p.unit}")
            elif in_figure is not None and named.scale not in (in_figure.scale, declared.scale):
                # the figure is read in the declared unit, so an answer per any other would be out by the two units
                out.append(f"{_label(key, p)} is written in {written[1]} and its unit is given as {beside}")
        elif written and unit_key(written[1]) != unit_key(beside):
            out.append(f"{_label(key, p)} is written in {written[1]} and its unit is given as {beside}")
    return out


def _worked_rate(from_unit: Any, to_unit: Any) -> str:
    """Why the unit converter is not asked: it multiplies by the hours of a day also where the working day stands under
    the line, so a rate per man-day would come out per hour the wrong way round. It also holds every currency,
    and a crew's day and one man's, at the same size. ("" when it can be asked.)"""
    if two_currencies(from_unit, to_unit):
        return f"{from_unit} and {to_unit} are different currencies and no exchange rate is given: multiply by the rate with arithmetic_step"
    if of_a_crew(from_unit) != of_a_crew(to_unit):
        return "a crew's time is not converted here: multiply the crew's days by its people and by the hours of the day with arithmetic_step"
    under = [sorted(n for part in normalise_rate(text).split("/")[1:] if (u := parse_unit(part)) for n in u.needs) for text in (from_unit, to_unit)]
    if under[0] == under[1]:
        return ""
    return "a rate per working day, man-day or crew-day is not converted here: use arithmetic_step with the working hours of the day"


def _amounts(params: dict[str, ParamSpec], given: dict[str, Any]) -> list[str]:
    return [k for k in given if k in params and params[k].kind in NUMERIC_KINDS and params[k].unit.strip().lower() in _AMOUNT_UNITS]


def _read(name: str, given: dict[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    read = normalise_inputs(name, given)
    return read, read.refusals()


def _wanted(key: str, params: dict[str, ParamSpec], spec: FormulaSpec) -> str:
    group = next((g for g in spec.required_groups if g[0] == key), (key,))
    def one(k: str) -> str:
        unit = params[k].unit
        return _label(k, params[k]) + (f" in {unit}" if unit not in ("", "-") else "")
    return " or ".join(one(k) for k in group)


def _run(spec: FormulaSpec, params: dict[str, ParamSpec], values: dict[str, Any], read: Any, asked: str, known: str,
         headline: Any, currency: str | None, counted: str | None, given: dict[str, Any]) -> dict[str, Any]:
    with recording_constants() as constants:
        try:
            result = as_plain(worked_exactly(spec.fn)(**{
                k: Exact.given(v) if params[k].kind == "number" and isinstance(v, (int, float)) and not isinstance(v, bool) else v
                for k, v in values.items()}))
        except ZeroDivisionError:
            return _refused(f"{spec.display_name}: these inputs divide by zero, so there is no figure to give", formula_key=spec.name)
        except OverflowError:
            return _refused(f"{spec.display_name}: the figure is too large to state", formula_key=spec.name)
        except (ArithmeticError, TypeError, ValueError) as exc:
            return _refused(f"{spec.display_name} cannot be worked on these inputs: {exc}", formula_key=spec.name)
    if "error" in result:
        needs = [k for k in result.get("needs_input") or result.get("missing") or [] if k in params]
        reason = _CODES_IN_WORDS.get(result["error"], result["error"])
        if needs and result["error"] not in _CODES_IN_WORDS and not any(k in reason or params[k].label in reason for k in needs):
            reason = reason.rstrip(".") + ": " + ", ".join(_wanted(k, params, spec) for k in needs)
        return _refused(f"{spec.display_name}: {reason}", formula_key=spec.name, missing=needs)
    if any(isinstance(v, float) and not math.isfinite(v) for v in result.values()):
        return _refused(f"{spec.display_name}: the figure is too large to state", formula_key=spec.name)
    not_used = _NOT_USED[spec.name](values, result) if spec.name in _NOT_USED else {}
    if spec.name == "concrete_volume" and not_used and "shape" not in values:
        return _refused(f"{spec.display_name}: the sizes are of more than one shape: {_CONCRETE_SHAPE_WORDS[result['shape']]} needs "
                        f"{', '.join(_CONCRETE_SHAPE_DIMENSIONS[result['shape']])}, and {', '.join(not_used)} is given too. "
                        "Give the sizes of one shape, or name the shape", formula_key=spec.name)
    said = " ".join(str(c.get("note") or "") for c in read.conversions)
    not_used |= {k: "no unit of this run needed it" for k, words in CONVERSION_CONTEXT.items()
                 if k in given and (k not in params or (spec.name == "pe_unit_convert" and words not in str(result.get("note")))) and words not in said}
    units = {k: u for k, v in result.items()
             if isinstance(v, (int, float)) and not isinstance(v, bool) and (u := _unit_of(spec, k, result, currency, counted))}
    main = headline or spec.main_output or (next(iter(spec.outputs)) if len(spec.outputs) == 1 else "")
    if isinstance(main, dict):
        answer = {old: result.get(new) for old, new in main.items()}
        unit = {old: units[new] for old, new in main.items() if new in units}
    elif main and result.get(main) is not None:
        answer, unit = result[main], units.get(main, "")
    else:
        answer, unit = result, units
    out = {
        "status": "success",
        "formula_key": spec.name,
        "formula_description": spec.description,
        "execution_result": answer,
        "unit": unit,
        "result": result,
        "units": units,
        "input_values": values,
        "conversions": list(read.conversions),
        # a default that only stands for "not given" is of its own type and is no figure the run used
        "defaults_used": {k: p.default for k, p in params.items()
                          if k not in values and type(p.default) in (int, float, bool, str) and p.default not in ("", "-")},
        "constants_used": constants.rows,
        "assumptions": _assumed(spec, params, values, result),
        "not_used": not_used,
        "not_worked": [k for k, v in result.items() if v is None and k.lower() not in params],
        "method": written_method(spec.fn),
    }
    if any(_is_money(p.unit) and k in values for k, p in params.items()):
        out["currency"] = currency
        if currency is None:
            out["note"] = "no currency was written with the amounts, so none is stated"
    if spec.standard:
        out["standard"] = spec.standard
    if known != spec.name:
        out["asked_as"] = asked
    return out


def _takes(p: ParamSpec, assumed: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"label": p.label, "type": p.kind, "required": p.required}
    if p.unit not in ("", "-"):
        out["unit"] = p.unit
    if p.kind in NUMERIC_KINDS and (p.lo is not None or p.hi is not None):
        out["range"] = _range_words(p.lo, p.hi, p.unit, p.above_lo)
    if type(p.default) in (int, float, bool, str) and p.default not in ("", "-"):
        out["default"] = p.default
    if assumed:
        out["assumed_when_not_given"] = assumed
    return out


def describe(name: Any) -> dict[str, Any]:
    """One formula: what it takes (label, unit, range, required), what it gives and how it is worked."""
    known = _names().get(_form(name)) if isinstance(name, str) and name.strip() else None
    if known is None:
        near = nearest(name) if isinstance(name, str) else []
        return _refused("no formula of that name is held" + (f"; the nearest are {', '.join(near)}" if near else ""), nearest=near)
    spec = get(ALIASES[known][0] if known in ALIASES else known)
    return {
        "status": "success", "formula_key": spec.name, "display_name": spec.display_name, "description": spec.description,
        "group": spec.owner, "inputs": {k: _takes(p, _ASSUMED.get((spec.name, k))) for k, p in parameters(spec).items()},
        "one_of_each": [list(g) for g in spec.required_groups], "outputs": dict(spec.outputs),
        "standard": spec.standard, "when_to_use": spec.when_to_use, "method": written_method(spec.fn),
    }


def list_formulas() -> dict[str, Any]:
    """Every formula held, each in a line with its inputs; ``describe`` gives one in full."""
    held = {s.name: {"display_name": s.display_name, "group": s.owner, "description": s.description, "params": list(s.params)} for s in all_specs()}
    return {"status": "success", "formula_library": held, "total_formulas": len(held), "old_names": {old: row[0] for old, row in ALIASES.items() if old != row[0]}}


TAKES = ("formula_key", "formula_description", "input_values", "operation")
#: Names of one field: every other block calls its operation an action.
SAME = (("operation", "action"),)


def gather(inside: Any, beside: Any, takes: Any = TAKES) -> dict[str, Any]:
    """The request of a call. ``inside`` is the input, which may be what a request sent; ``beside`` is what the product says.
    Where the two differ the call is refused, and the figures of ``input_values`` are held against each other one by one."""
    if inside is not None and not isinstance(inside, dict):
        raise NotOneCall("give an object with formula_key and input_values")
    both = [{} if place is None else dict(place) for place in (inside, beside)]
    figures = [place.get("input_values") for place in both]
    if all(isinstance(values, dict) for values in figures):
        asked, product = ({plain_name(k) for k, v in values.items() if v is not None} for values in figures)
        reads = sorted(k for k in asked - product if k.endswith("_unit") and k.removesuffix("_unit") in product)
        try:
            if reads:
                raise NotOneCall(f"{', '.join(reads)} would give another meaning to a figure that is said beside the input, which is not the request's to change")
            together = one_call(*figures)
        except NotOneCall as exc:
            raise NotOneCall(f"input_values: {exc}") from None
        both[0]["input_values"] = both[1]["input_values"] = together
    return one_call(*both, takes, SAME)


def _as_named(values: dict[Any, Any], words: set[str]) -> dict[str, Any]:
    plain = {plain_name(word): word for word in words}
    out: dict[str, Any] = {}
    seen: dict[str, Any] = {}
    for raw, value in values.items():
        name = raw if raw in words else plain.get(plain_name(raw), str(raw).strip())
        if name in out:
            raise NotOneCall(f"{name} is written in two ways, {str(seen[name])[:60]!r} and {str(raw)[:60]!r}: only one can count, so give one")
        out[name], seen[name] = value, raw
    return out


def ask(request: Any) -> dict[str, Any]:
    """One request as an object: ``formula_key`` and ``input_values`` to run a formula; ``operation`` is ``run`` when it
    is left out, or ``list``, or ``describe`` with a ``formula_key``."""
    if not isinstance(request, dict):
        return _refused("give an object with formula_key and input_values")
    operation = request.get("operation") or "run"
    name = request.get("formula_key") or request.get("formula_description")
    if operation == "list":
        return list_formulas()
    if operation == "describe":
        return describe(name)
    if operation not in ("run", "auto"):
        return _refused(f"operation {str(operation)[:40]!r} is not one of run, list, describe")
    return calculate(name, request.get("input_values"))
