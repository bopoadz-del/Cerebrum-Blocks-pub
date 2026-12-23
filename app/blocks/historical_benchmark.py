"""Historical benchmark block — lightweight, extensible unit-rate source.

Indicative unit rates for common construction items, each with what it covers
(``basis``: the material alone, supplied and fixed, or plant and labour only),
so that rates of different kinds are never added up unseen. The figures are
general knowledge and come from no publication; every answer says so.

A rate is given for a place only with a location factor from a table the
operator supplies, whose row names its published source. Without one the answer
says that no factor is known and gives no figure. Real project data is kept
through the ``record`` action (learning_engine).
"""

import json
import math
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.core.universal_base import UniversalBlock


#: What a rate covers, said with every figure so that rates of different bases are not added up blindly.
_BASIS_NOTE: Dict[str, str] = {
    "material": "supply only — placing/fixing labour NOT included",
    "all_in": "supply-and-fix (material + labour) in place",
    "plant_labour": "plant + labour only — no material",
}

# Base USD rates for frequently-estimated construction items: indicative
# general-knowledge figures, not a priced rate book and from no publication.
_BASE_RATES: Dict[str, Dict[str, Any]] = {
    "concrete": {
        "unit": "m3",
        "base_usd": 150.0,
        "basis": "material",
        "note": "Ready-mix concrete supply, typical 30 MPa (excl. place/pour/finish).",
    },
    "ready-mix concrete": {
        "unit": "m3",
        "base_usd": 150.0,
        "basis": "material",
        "note": "Ready-mix concrete supply, typical 30 MPa (excl. place/pour/finish).",
    },
    "steel": {
        "unit": "kg",
        "base_usd": 1.0,
        "basis": "material",
        "note": "Reinforcing steel / rebar supply (excl. cut/bend/fix).",
    },
    "rebar": {
        "unit": "kg",
        "base_usd": 1.0,
        "basis": "material",
        "note": "Reinforcing steel / rebar supply (excl. cut/bend/fix).",
    },
    "reinforcing steel": {
        "unit": "kg",
        "base_usd": 1.0,
        "basis": "material",
        "note": "Reinforcing steel / rebar supply (excl. cut/bend/fix).",
    },
    "formwork": {
        "unit": "m2",
        "base_usd": 35.0,
        "basis": "all_in",
        "note": "Traditional formwork, incl. labour for erection/stripping.",
    },
    "structural steel": {
        "unit": "kg",
        "base_usd": 2.5,
        "basis": "material",
        "note": "Fabricated structural steel sections supply (excl. erection).",
    },
    "blockwork": {
        "unit": "m2",
        "base_usd": 45.0,
        "basis": "all_in",
        "note": "Concrete masonry unit blockwork, supply and lay.",
    },
    "plaster": {
        "unit": "m2",
        "base_usd": 18.0,
        "basis": "all_in",
        "note": "Internal plaster finish, applied.",
    },
    "paint": {
        "unit": "m2",
        "base_usd": 12.0,
        "basis": "all_in",
        "note": "Emulsion paint, two coats, applied.",
    },
    "tiles": {
        "unit": "m2",
        "base_usd": 60.0,
        "basis": "all_in",
        "note": "Ceramic floor/wall tiles, incl. fixing.",
    },
    "excavation": {
        "unit": "m3",
        "base_usd": 15.0,
        "basis": "plant_labour",
        "note": "Bulk excavation, machine (plant + operator).",
    },
    "backfill": {
        "unit": "m3",
        "base_usd": 20.0,
        "basis": "all_in",
        "note": "Imported granular backfill and compaction.",
    },
    "asphalt": {
        "unit": "m2",
        "base_usd": 40.0,
        "basis": "all_in",
        "note": "Asphalt paving, 50 mm, laid.",
    },
    "earthworks": {
        "unit": "m3",
        "base_usd": 15.0,
        "basis": "plant_labour",
        "note": "Bulk earthworks (plant + labour).",
    },
}

# Regional location factors are data, not code. No table ships with the
# block: the earlier inlined figures named no published source and were
# removed (ORDERS 1030Z). A table is supplied via config["location_factors_path"];
# every row must name its own published source, and a row that does not is
# not used (the location then answers no_location_factor).


def load_location_factors(path: Path) -> Tuple[Dict[str, Tuple[float, Dict[str, Any]]], Dict[str, str], Dict[str, Any]]:
    """Return (sourced rows {loc: (factor, row source)}, unsourced {loc: reason}, table source)."""
    path = Path(path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    source = doc.get("source")
    if not isinstance(source, dict) or not source.get("origin"):
        raise ValueError(f"{path}: location factors carry no source record")
    table = doc.get("factors")
    if not isinstance(table, dict) or not table:
        raise ValueError(f"{path}: location factors table is missing or empty")
    sourced: Dict[str, Tuple[float, Dict[str, Any]]] = {}
    unsourced: Dict[str, str] = {}
    for k, row in table.items():
        v = row.get("factor") if isinstance(row, dict) else row
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{path}: location factor for {k!r} is not a number: {v!r}") from None
        if not math.isfinite(f) or f <= 0:
            raise ValueError(f"{path}: location factor for {k!r} must be a finite positive number, got {v!r}")
        row_src = row.get("source") if isinstance(row, dict) else None
        if isinstance(row_src, dict) and str(row_src.get("publication") or "").strip():
            sourced[_normalize(k)] = (f, row_src)
        else:
            unsourced[_normalize(k)] = "its row names no published source"
    return sourced, unsourced, {**source, "path": str(path)}


# Project-type factors.
_PROJECT_TYPE_FACTORS: Dict[str, float] = {
    "general_building": 1.0,
    "building": 1.0,
    "data_center": 1.15,
    "solar_plant": 0.95,
    "wind_farm": 1.05,
    "infrastructure": 0.95,
    "industrial": 1.10,
    "residential": 0.95,
    "commercial": 1.0,
    "healthcare": 1.20,
}


def _normalize(text: str) -> str:
    return (
        (text or "")
        .lower()
        .replace("/", " ")
        .replace("-", " ")
        .replace("_", " ")
        .replace("  ", " ")
        .strip()
    )


def _match_item(name: str) -> Tuple[Optional[str], List[str]]:
    """(the rate the item's words name, or None; the rates between which its words leave the choice open).

    Every word of the rate's name stands in the item ("concrete_slab" is concrete), and the name with the most words
    wins: "fabricated structural steel" is structural steel and not rebar. An item that names two different things
    ("concrete formwork") is left to the caller.
    """
    words = set(re.findall(r"[^\W_]+", name.lower()))
    words |= {f"{word}s" for word in words} | {word.removesuffix("ing") for word in words}  # tile, painting
    named = {key: re.findall(r"[^\W_]+", key) for key in _BASE_RATES}
    held = [key for key, parts in named.items() if all(part in words for part in parts)]
    longest = [key for key in held if len(named[key]) == max(len(named[k]) for k in held)]
    if len({json.dumps(_BASE_RATES[key], sort_keys=True) for key in longest}) > 1:
        return None, longest
    return (longest[0] if longest else None), []


def _location_note(location: Optional[str]) -> str:
    """What the answer says when no location factor is known."""
    given = f"No location factor is known for {location!r}" if location else "No location was given, so no location factor is known"
    return f"{given}: no rate is given. Take a supplier's quote, or supply a table of published location factors."


class HistoricalBenchmarkBlock(UniversalBlock):
    name = "historical_benchmark"
    version = "1.0.0"
    description = "Indicative construction unit rates, each with what it covers; a place is priced only with a sourced location factor"
    layer = 2
    tags = ["construction", "cost", "benchmark", "unit-rates"]
    requires = []

    default_config = {
        "confidence": "low",
        "source_note": "Indicative general-knowledge rates, from no publication — a day-one fallback. Replace with your project "
                       "rates / supplier quotes for pricing.",
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if isinstance(input_data, str) and not input_data.lstrip().startswith("{"):
            input_data = {"item": input_data}
        input_data, refusal = self.input_object(input_data, "give {'item': 'concrete', 'location': ...}")
        if refusal:
            return {"status": "error", "error": refusal}
        action = params.get("action") or input_data.get("action") or "lookup"
        if action not in ("lookup", "record"):
            return {"status": "error", "error": f"Unknown action: {action}. Use: lookup, record"}

        if action == "record":
            # Delegate to the learning engine's real correction path — a
            # recorded sample must actually land in the credibility ledger,
            # not return a vacuous success.
            correction = input_data.get("correction_data") or {}
            if not isinstance(correction, dict):
                return {"status": "error", "action": "record", "error": "correction_data must be a record"}
            formula_id = (
                correction.get("formula_id")
                or input_data.get("formula_id")
                or params.get("formula_id")
            )
            predicted = correction.get("predicted", input_data.get("predicted"))
            actual = correction.get("actual", input_data.get("actual"))
            if not formula_id or predicted is None or actual is None:
                return {
                    "status": "error",
                    "action": "record",
                    "error": "record requires correction_data or "
                             "formula_id + predicted + actual",
                }
            for name, value in (("predicted", predicted), ("actual", actual)):
                try:
                    fine = not isinstance(value, bool) and math.isfinite(float(value))
                except (TypeError, ValueError):
                    fine = False
                if not fine:
                    return {"status": "error", "action": "record", "error": f"{name} must be a number, not {value!r}"}
            try:
                from app.blocks.learning_engine import LearningEngineBlock

                engine = LearningEngineBlock()
                result = await engine.process(
                    {
                        "operation": "record_correction",
                        "correction_data": {
                            "formula_id": formula_id,
                            "predicted": predicted,
                            "actual": actual,
                        },
                    },
                    params,
                )
                return {**result, "action": "record"}
            except Exception as exc:
                return {
                    "status": "error",
                    "action": "record",
                    "error": "learning_engine.record_correction failed: "
                             f"{type(exc).__name__}: {exc}",
                }

        asked = {name: params.get(name) or input_data.get(name) for name in ("item", "unit", "location", "project_type")}
        for name, value in asked.items():
            if value is not None and not isinstance(value, str):
                return {"status": "error", "action": "lookup", "error": f"{name} must be text, not {type(value).__name__}"}
        item, unit = (asked["item"] or "").strip(), (asked["unit"] or "").strip()
        location, project_type = (asked["location"] or "").strip(), (asked["project_type"] or "").strip()
        if not item:
            return {"status": "error", "action": "lookup", "error": "item is required: name what is to be priced"}

        key, choice = _match_item(item)
        if choice:
            return {
                "status": "error",
                "action": "lookup",
                "item": item,
                "error": f"'{item}' names more than one item with a rate ({', '.join(choice)}): ask for one of them",
            }
        if not key:
            return {
                "status": "error",
                "action": "lookup",
                "item": item,
                "error": f"No benchmark rate available for '{item}'. Provide a supplier quote or add a custom rate.",
            }

        base = _BASE_RATES[key]
        covers = {"basis": base["basis"], "basis_note": _BASIS_NOTE[base["basis"]], "note": base["note"]}

        def _no_factor(reason: str, table_source: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
            return {
                "status": "no_location_factor",
                "action": "lookup",
                "item": item,
                "matched_key": key,
                "location": location or None,
                "location_matched": False,
                "location_note": _location_note(location),
                **covers,
                "canonical_unit": base["unit"],
                "location_factor_source": table_source,
                "reason": reason,
            }

        table_path = self.config.get("location_factors_path")
        if not table_path:
            return _no_factor("no location factor table is configured (config location_factors_path)")
        try:
            sourced, unsourced, table_source = load_location_factors(table_path)
        except (OSError, ValueError) as exc:
            return {
                "status": "error",
                "action": "lookup",
                "item": item,
                "error": f"location factors unavailable: {type(exc).__name__}: {exc}",
            }
        norm = _normalize(location)
        if norm in unsourced:
            return _no_factor(f"{location!r} is in {table_source['path']} but {unsourced[norm]}", table_source)
        if norm not in sourced:
            return _no_factor(f"{location!r} is not listed in {table_source['path']} ({len(sourced)} sourced rows)", table_source)
        loc_factor, row_source = sourced[norm]
        factor_source = {**table_source, **row_source}
        project_key = _normalize(project_type).replace(" ", "_")
        proj_factor = _PROJECT_TYPE_FACTORS.get(project_key, 1.0)
        product = Decimal(str(base["base_usd"])) * Decimal(str(loc_factor)) * Decimal(str(proj_factor))
        adjusted = float(product.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

        return {
            "status": "success",
            "action": "lookup",
            "item": item,
            "matched_key": key,
            **covers,
            "unit": unit or base["unit"],
            "canonical_unit": base["unit"],
            "rate_is_per": base["unit"],
            "rates": {
                "base_usd": base["base_usd"],
                "adjusted_usd": adjusted,
                "currency": "USD",
            },
            "factors": {
                "location_factor": loc_factor,
                "location_matched": True,
                "location_factor_source": factor_source,
                "project_type_factor": proj_factor,
                "project_type_matched": project_key in _PROJECT_TYPE_FACTORS,
                "location": location,
                "project_type": project_type or None,
            },
            "source_note": self.config.get("source_note"),
            "confidence": self.config.get("confidence"),
        }
