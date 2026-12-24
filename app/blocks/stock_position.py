"""Stock position: what a stock list says of each item in each place, worked out row by row.

From on hand and daily sales the days of cover; against the list's own reorder point and safety stock whether the stock is at or
below them; stock below zero; the difference between two counts; stock that does not sell. How few or how many days of cover, or how
large a difference, deserves attention is the user's to say: without a limit the figures are given and nothing is marked by them.

One figure never hides another: a row is looked at in every way its figures allow, and what could not be worked out is named with the
reason. A row without an item or a quantity on hand is left out and named. Two rows for one item in one place are both kept and named;
nothing is added up. Which column of the list holds what is said in ``columns``; a column that already has the field's name needs no
word. A text such as "1,200" or "n/a" is no number here and is not guessed at.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, List, Optional, Tuple

from app.core.http_errors import error_kind
from app.core.one_call import plain_name
from app.core.product_says import number, terms
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

#: What a row can say, and what each is.
TEXTS = {"item": "the item's code", "place": "the shop, store or bin", "name": "what the item is called", "unit": "pieces, kg"}
FIGURES = {
    "on_hand": "the quantity there now", "daily_sales": "how many go out a day, on average", "reorder_point": "the stock at which to order",
    "safety_stock": "the stock kept in reserve", "last_count": "the count before", "current_count": "the count now",
}
LIMITS = {
    "cover_low_days": "cover_low: days of cover at or below it", "cover_high_days": "cover_high: days of cover at or above it",
    "count_difference_percent": "count_difference: a count that moved by so many percent or more, up or down",
}
MARKS = ("negative_stock", "at_or_below_reorder_point", "at_or_below_safety_stock", "no_sales", "cover_low", "cover_high", "count_difference")

Row = Dict[str, Any]


def _shown(value: Decimal) -> Any:
    return int(value) if value == value.to_integral_value() else float(value)


def _two(value: Decimal) -> Any:
    return float(value.quantize(Decimal("0.01"), ROUND_HALF_UP))


def _quantity(value: Any, name: str) -> Decimal:
    found = number(value, name)
    if found and not -9 <= found.adjusted() < 15:
        raise ValueError(f"{name}: {str(value)[:40]} is too {'large' if found.adjusted() > 0 else 'small'} for a quantity")
    return found


def _blank(value: Any) -> bool:
    return value is None or isinstance(value, str) and not value.strip()


class StockPositionBlock(UniversalBlock):
    """Cover, reorder and safety stock, counts and unsold stock, per item and place."""

    name = "stock_position"
    version = "1.0.0"
    description = (
        "From a stock list, for every item in every place: days of cover, whether stock is at or below its reorder point or safety stock, stock below "
        "zero, the difference between two counts, and stock with no sales. The reorder point and safety stock are the list's own; how few or many days "
        "of cover or how large a count difference to mark is the user's to say and has no default. Rows it cannot use, figures it cannot work out, "
        "columns it did not read and items listed twice are all named. It computes; it does not say what to order."
    )
    layer = 3
    tags = ["inventory", "stock", "retail", "deterministic"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    one_call = True

    ui_schema = {
        "input": {"type": "json", "multiline": True, "placeholder": '{"rows": [{"item": "A1", "place": "north", "on_hand": 12, "daily_sales": 4, "reorder_point": 20}]}'},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
        "input_fields": [
            {"name": "rows", "type": "array", "label": "The stock list, a record for each row: " + "; ".join(f"{k} ({v})" for k, v in {**TEXTS, **FIGURES}.items()), "required": True},
            {"name": "columns", "type": "json", "label": 'Where the list has other headings, which one holds what: {"item": "SKU", "daily_sales": "Avg per day"}'},
            {"name": "cover_low_days", "type": "number", "label": "The user's limit: mark days of cover at or below it. Without it none is marked"},
            {"name": "cover_high_days", "type": "number", "label": "The user's limit: mark days of cover at or above it. Without it none is marked"},
            {"name": "count_difference_percent", "type": "number", "label": "The user's limit: mark a difference between two counts of so many percent or more. Without it none is marked"},
        ],
    }

    @only_what_is_said(keep=("rows",))
    async def process(self, input_data: Any, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        try:
            return self._position(input_data)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}

    def _limits(self, said: Dict[str, Any]) -> Dict[str, Decimal]:
        found = {}
        for name in LIMITS:
            value = terms(said, None, self.config, (name,)).get(name)
            if value is not None:
                found[name] = _quantity(value, name)
                if found[name] < 0 or name == "count_difference_percent" and found[name] == 0:
                    raise ValueError(f"{name} must be {'more than 0' if name == 'count_difference_percent' else '0 or more'}")
        if "cover_low_days" in found and "cover_high_days" in found and found["cover_low_days"] >= found["cover_high_days"]:
            raise ValueError("cover_low_days must be less than cover_high_days")
        return found

    @staticmethod
    def _columns(rows: List[Any], said: Any) -> Tuple[Dict[str, List[Any]], List[str]]:
        """Which headings hold each field, and those that hold none."""
        fields = {**TEXTS, **FIGURES}
        said = {} if said is None else said
        if not isinstance(said, dict) or not all(isinstance(v, str) for v in said.values()):
            raise ValueError('columns must say which heading holds which field, as {"item": "SKU"}')
        unknown = [str(name) for name in said if name not in fields]
        if unknown:
            raise ValueError(f"columns: there is no field {', '.join(unknown)}; the fields are {', '.join(fields)}")
        headings = list(dict.fromkeys(heading for row in rows if isinstance(row, dict) for heading in row))
        where: Dict[str, List[Any]] = {}
        for field, heading in said.items():
            where[field] = [h for h in headings if str(h).strip() == heading.strip()]
            if not where[field]:
                raise ValueError(f"columns: no row has the heading {heading!r} that is said to hold {field}")
        taken = [h for found in where.values() for h in found]
        for heading in headings:
            field = plain_name(heading)
            if field in fields and field not in said and heading not in taken:
                where.setdefault(field, []).append(heading)
        for field, found in where.items():
            if len(found) > 1:
                raise ValueError(f"{field} stands under {' and '.join(repr(str(h)) for h in found)}; say in columns which one counts")
        read = {h for found in where.values() for h in found}
        return where, [str(h) for h in headings if h not in read]

    @staticmethod
    def _read(row: Row, where: Dict[str, List[Any]]) -> Tuple[Row, Dict[str, str]]:
        """What the row says, and why each figure that it lacks is not there."""
        cells = {field: row.get(found[0]) for field, found in where.items()}
        said: Row = {field: None if _blank(cells.get(field)) else str(cells[field]).strip() for field in TEXTS}
        why: Dict[str, str] = {}
        for field in FIGURES:
            said[field] = None
            if _blank(cells.get(field)):
                why[field] = f"no {field}"
                continue
            try:
                said[field] = _quantity(cells[field], field)
            except ValueError as exc:
                why[field] = str(exc)
                continue
            if said[field] < 0 and field != "on_hand":
                why[field] = f"{field} is below zero ({_shown(said[field])})"
                said[field] = None
        return said, why

    def _position(self, given: Dict[str, Any]) -> Dict[str, Any]:
        rows = given.get("rows")
        if not isinstance(rows, (list, tuple)) or not rows:
            raise ValueError("rows is required: the stock list, a record for each row")
        limits = self._limits(given)
        where, not_read = self._columns(list(rows), given.get("columns"))
        positions: List[Row] = []
        left_out: List[Row] = []
        for at, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                left_out.append({"row": at, "why": f"it is no row of named fields but {type(row).__name__}"})
                continue
            if all(_blank(value) for value in row.values()):
                left_out.append({"row": at, "why": "the row is empty"})
                continue
            said, why = self._read(row, where)
            lacks = [text for text in ("no item" if said["item"] is None else "", why.get("on_hand", "")) if text]
            if lacks:
                left_out.append({"row": at, "item": said["item"], "place": said["place"], "why": "; ".join(lacks)})
                continue
            positions.append({"row": at, **self._one(said, why, limits)})
        if not positions:
            first = "; ".join(f"row {r['row']}: {r['why']}" for r in left_out[:5])
            more = f"; and {len(left_out) - 5} more" if len(left_out) > 5 else ""
            return {"status": "error", "error": f"none of the {len(rows)} rows has an item and a quantity on hand ({first}{more})", "left_out": left_out}
        same: Dict[Tuple[Any, Any], List[int]] = {}
        for found in positions:
            same.setdefault((found["item"], found["place"]), []).append(found["row"])
        return {
            "status": "success", "rows": len(rows), "used": len(positions), "positions": positions,
            "marked": {mark: [{k: p[k] for k in ("row", "item", "place")} for p in positions if mark in p["marks"]] for mark in MARKS},
            "left_out": left_out,
            "listed_more_than_once": [{"item": item, "place": place, "rows": at} for (item, place), at in same.items() if len(at) > 1],
            "limits": {name: _shown(value) for name, value in limits.items()},
            "not_marked": [f"{what}: no {name} was given" for name, what in LIMITS.items() if name not in limits],
            "columns_not_read": not_read,
            "how": "days of cover = on_hand / daily_sales; difference = current_count - last_count, its percent of last_count. Shown to 2 decimals, compared unrounded",
        }

    @staticmethod
    def _one(said: Row, why: Dict[str, str], limits: Dict[str, Decimal]) -> Row:
        on_hand, sales, marks, lacks = said["on_hand"], said["daily_sales"], [], {}
        out: Row = {field: said[field] for field in TEXTS} | {"on_hand": _shown(on_hand)}

        cover = None
        if on_hand < 0:
            marks.append("negative_stock")
            lacks["days_of_cover"] = "the stock is below zero"
        elif sales is None:
            lacks["days_of_cover"] = why["daily_sales"]
        elif sales == 0:
            lacks["days_of_cover"] = "nothing is sold"
        else:
            cover = on_hand / sales
        if sales == 0 and on_hand > 0:
            marks.append("no_sales")
        out["days_of_cover"] = None if cover is None else _two(cover)

        for field in ("reorder_point", "safety_stock"):
            mark, level = f"at_or_below_{field}", said[field]
            out[field] = None if level is None else _shown(level)
            out[mark] = None if level is None else on_hand <= level
            if level is None:
                lacks[mark] = why[field]
            elif out[mark]:
                marks.append(mark)

        last, now, share = said["last_count"], said["current_count"], None
        out["count_difference"] = None
        if last is None or now is None:
            lacks["count_difference"] = "; ".join(why[field] for field in ("last_count", "current_count") if field in why)
        else:
            out["count_difference"] = _shown(now - last)
            if last > 0:
                share = (now - last) / last * 100
            elif now != last:
                lacks["count_difference_percent"] = "the last count was 0"
            else:
                share = Decimal(0)
        out["count_difference_percent"] = None if share is None else _two(share)

        low, high, large = limits.get("cover_low_days"), limits.get("cover_high_days"), limits.get("count_difference_percent")
        if cover is not None and low is not None and cover <= low:
            marks.append("cover_low")
        if cover is not None and high is not None and cover >= high:
            marks.append("cover_high")
        if large is not None and share is not None and abs(share) >= large:
            marks.append("count_difference")
        return {**out, "marks": marks, "not_worked_out": lacks}
