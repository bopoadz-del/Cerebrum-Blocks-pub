"""Historical benchmark: what chosen items did over a past period, held against a benchmark.

The caller gives the past values (``series``), or the product wired a source for them. For each item the block works out the
return from the first day of the period to the last, and the same for the benchmark over the same two dates; then the average
of the chosen items, how many won and lost, and the difference to the benchmark in percentage points. Which items are chosen
the caller says by name (``items``) or by a ``formula`` on their figures ("pe_ratio < 20 and debt_to_equity < 0.5").

Nothing is filled in. A day without a value is said to be missing; an earlier value stands for it only where the caller says how
many days back one may be (``max_days_back``), and the answer names the day it is of. A figure that a formula asks for and that
was not given leaves the item undecided, and so does one of a day after the period began: nobody could have chosen by it then.

The return is the change of the values that are given: dividends, fees and tax count only as far as the values hold them. No past
return says what comes next.
"""

from __future__ import annotations

import inspect
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from app.core.http_errors import error_kind
from app.core.one_call import NotOneCall, one_call
from app.core.product_says import number
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

TAKES = ("action", "series", "items", "benchmark", "start", "end", "max_days_back", "formula", "metrics")
SHOWN = 50  # missing days and left-out rows that are listed; the count is always of all
Row = Dict[str, Any]


def _date(value: Any, name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip()).date()
        except ValueError:
            pass
    raise ValueError(f"{name} is required, as a date like 2026-01-31" if value is None else f"{name} must be a date like 2026-01-31, not {str(value)[:40]!r}")


def _figure(value: Any, name: str) -> Decimal:
    found = number(value, name)
    if found and not (found.adjusted() < 15 and found.as_tuple().exponent > -30):  # type: ignore[operator]
        raise ValueError(f"{name} {str(value)[:40]} is no figure that can be compared")
    return found


def _shown(value: Decimal, places: int = 4) -> float:
    """A percentage as it is answered: four places, and nought without a sign."""
    return float(round(value, places)) + 0.0


def chart_rows(answer: Dict[str, Any]) -> Row:
    """The series in a provider's daily chart answer: ``chart.result[0]`` with ``timestamp`` (seconds since 1970), the closing
    values beside them and the exchange's hours from UTC. The day is the day at the exchange. A day the provider answers with
    no value stays in the rows as one without."""
    found = ((answer.get("chart") or {}).get("result") or [None])[0]
    if not isinstance(found, dict):
        raise ValueError("the chart answer holds no values")
    times, meta = found.get("timestamp") or [], found.get("meta") or {}
    closes = ((found.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    offset = meta.get("gmtoffset")
    if len(times) != len(closes):
        raise ValueError(f"the chart answer has {len(times)} times and {len(closes)} values")
    if isinstance(offset, bool) or not isinstance(offset, (int, float)):
        raise ValueError("the chart answer does not say the exchange's time zone (gmtoffset), so nobody can say which day a value is of")
    return {
        "values": [{"date": datetime.fromtimestamp(at + offset, timezone.utc).date().isoformat(), "value": close} for at, close in zip(times, closes)],
        **({"unit": meta["currency"]} if meta.get("currency") else {}), "basis": "close",
    }


class _Series:
    """The past values of one item, and every row that was none."""

    def __init__(self, item: str, given: Any):
        if isinstance(given, dict) and "chart" in given:
            given = chart_rows(given)
        said = given if isinstance(given, dict) else {}
        rows = said.get("values") if isinstance(given, dict) else given
        if not isinstance(rows, (list, tuple)):
            raise ValueError("its series must be a list of rows of date and value, or an object with values, unit and basis")
        self.unit, self.basis = said.get("unit"), said.get("basis")
        self.values: Dict[date, Decimal] = {}
        self.left_out: List[Row] = []
        two: Set[date] = set()
        for at, row in enumerate(rows, 1):
            try:
                if not isinstance(row, dict):
                    raise ValueError("it is no row of date and value")
                day = _date(row.get("date"), "date")
                both = [row[name] for name in ("value", "close") if row.get(name) is not None]
                if not both or both[0] == "":
                    raise ValueError(f"{day} came without a value")
                value = _figure(both[0], "value")
                if len(both) > 1 and _figure(both[1], "close") != value:
                    raise ValueError(f"{day} has a value and another close")
                if value < 0:
                    raise ValueError(f"{day} has a value below nought")
                if self.values.setdefault(day, value) != value:
                    two.add(day)
                    raise ValueError(f"{day} has two different values; neither is taken")
            except ValueError as exc:
                self.left_out.append({"item": item, "row": at, "why": str(exc)})
        for day in two:
            del self.values[day]

    def day(self, wanted: date, back: Optional[int]) -> date:
        """The day whose value counts for ``wanted``. ValueError says why there is none."""
        if wanted in self.values:
            return wanted
        if back is None:
            raise ValueError(f"it has no value of {wanted}; say max_days_back if an earlier one may stand for it")
        earlier = [day for day in self.values if wanted - timedelta(days=back) <= day < wanted]
        if not earlier:
            raise ValueError(f"it has no value of {wanted} nor of the {back} days before")
        return max(earlier)

    def change(self, first: date, last: date) -> Decimal:
        """The return in per cent from one day to the other."""
        if last <= first:
            raise ValueError(f"the same value, of {first}, would stand for both ends of the period")
        if not self.values[first]:
            raise ValueError(f"its value of {first} is nought, so there is no return from it")
        return (self.values[last] - self.values[first]) / self.values[first] * 100

    def ends(self, first: date, last: date) -> Row:
        return {"from": {"date": first.isoformat(), "value": float(self.values[first])}, "to": {"date": last.isoformat(), "value": float(self.values[last])},
                **({"unit": self.unit} if self.unit else {}), **({"basis": self.basis} if self.basis else {})}


# -- the formula -------------------------------------------------------------

_TOKEN = re.compile(r"\s*(?:(?P<op><=|>=|==|!=|<|>|=)|(?P<par>[()])|(?P<num>[-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?(?![\w.]))|(?P<name>[a-z_]\w*))")
_HOLDS: Dict[str, Callable[[Decimal, Decimal], bool]] = {
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "=": lambda a, b: a == b, "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
}
Test = Callable[[Dict[str, Decimal], Set[str]], Optional[bool]]


def read_formula(formula: Any) -> Test:
    """``name < number`` joined by ``and`` and ``or`` (``and`` binds first) with brackets. What is not that is refused, never
    read as a formula that chooses nothing. The test answers None where a figure it needs is not there, and names it."""
    if not isinstance(formula, str) or not formula.strip():
        raise ValueError("formula must be a text like 'pe_ratio < 20 and debt_to_equity < 0.5'")
    text, tokens, at = formula.lower().rstrip(), [], 0
    while at < len(text):
        found = _TOKEN.match(text, at)
        if not found:
            raise ValueError(f"the formula cannot be read from {text[at:at + 30].strip()!r} on")
        tokens.append((str(found.lastgroup), found.group(str(found.lastgroup))))
        at = found.end()
    tokens.append(("end", ""))
    here = 0

    def take(kind: str, what: str) -> str:
        nonlocal here
        if tokens[here][0] != kind or (kind == "name" and tokens[here][1] in ("and", "or")):
            raise ValueError(f"the formula needs {what} where it has {tokens[here][1] or 'its end'!r}")
        here += 1
        return tokens[here - 1][1]

    def joined(word: str, inner: Callable[[], Test], settles: bool) -> Test:
        nonlocal here
        parts = [inner()]
        while tokens[here] == ("name", word):
            here += 1
            parts.append(inner())

        def test(figures: Dict[str, Decimal], lacks: Set[str]) -> Optional[bool]:
            missing: Set[str] = set()
            answers = [part(figures, missing) for part in parts]
            if settles in answers:
                return settles
            lacks |= missing
            return None if None in answers else not settles

        return test if len(parts) > 1 else parts[0]

    def one() -> Test:
        nonlocal here
        if tokens[here] == ("par", "("):
            here += 1
            inside = either()
            if tokens[here] != ("par", ")"):
                raise ValueError("a bracket of the formula is not closed")
            here += 1
            return inside
        name, op = take("name", "the name of a figure"), take("op", "one of < <= > >= = !=")
        bound = _figure(take("num", "a number"), "the formula's")

        def test(figures: Dict[str, Decimal], lacks: Set[str]) -> Optional[bool]:
            if name not in figures:
                lacks.add(name)
                return None
            return _HOLDS[op](figures[name], bound)

        return test

    def either() -> Test:
        return joined("or", lambda: joined("and", one, False), True)

    whole = either()
    take("end", "'and', 'or' or its end")
    return whole


def _chosen(item: str, metrics: Dict[str, Any], test: Test, start: date) -> bool:
    """Whether the formula takes the item by what was known when the period began. ValueError says why nobody can tell."""
    given = metrics.get(item)
    if not isinstance(given, dict):
        raise ValueError("metrics hold no figures for it")
    day = given.get("at")
    if day is None:
        raise ValueError("its metrics do not say of which day they are (at)")
    known = _date(day, "at")
    if known > start:
        raise ValueError(f"its metrics are of {known}, after the period began on {start}: nobody could have chosen by them then")
    figures: Dict[str, Decimal] = {}
    for name, value in given.items():
        if name != "at" and value is not None and value != "":
            if str(name).lower() in figures:
                raise ValueError(f"its metrics hold {str(name)[:40]} twice")
            figures[str(name).lower()] = _figure(value, str(name)[:40])
    lacks: Set[str] = set()
    answer = test(figures, lacks)
    if answer is None:
        raise ValueError(f"its metrics do not hold {', '.join(sorted(lacks))}")
    return answer


# -- the block ---------------------------------------------------------------

class HistoricalBenchmarkBlock(UniversalBlock):
    """Past returns of chosen items against a benchmark."""

    name = "historical_benchmark"
    version = "2.0.0"
    description = (
        "Holds the past values of chosen items against a benchmark over a period: the return of each, their plain average, how many won and lost, and the "
        "difference to the benchmark over the same dates, in percentage points. The caller gives the values, or the product wired a source for them "
        "(history_source); the block fetches nothing itself. Items are chosen by name, or by a formula on figures that were known when the period began: "
        "later figures are refused. A day without a value is named and never filled in; an earlier value stands for it only within max_days_back. Rows that "
        "are none, items that could not be measured and the reason are listed. It holds no rates or values of its own and says nothing of the future."
    )
    layer = 2
    tags = ["benchmark", "performance", "backtest", "time-series"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    takes = TAKES
    server_words = ()  # a word it does not know is refused, the server's too
    ACTIONS = ("compare",)

    ui_schema = {
        "input": {"type": "json", "multiline": True, "placeholder": (
            '{"series": {"A": [{"date": "2026-01-02", "value": 50}, {"date": "2026-06-30", "value": 60}], "index": [{"date": "2026-01-02", "value": 400}, '
            '{"date": "2026-06-30", "value": 420}]}, "benchmark": "index", "start": "2026-01-02", "end": "2026-06-30"}')},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
        "input_fields": [
            {"name": "series", "type": "json", "label": "The past values by item, the benchmark's too: a list of rows of date and value (or close), or an object with "
             "values, unit and basis. Not needed where the product wired a source, and then only beside the input"},
            {"name": "benchmark", "type": "string", "label": "The name of the series the items are held against", "required_for": ["compare"]},
            {"name": "start", "type": "string", "label": "First day of the period, as 2026-01-31", "required_for": ["compare"]},
            {"name": "end", "type": "string", "label": "Last day of the period", "required_for": ["compare"]},
            {"name": "items", "type": "array", "label": "The items by name; left out, every series but the benchmark"},
            {"name": "max_days_back", "type": "number", "label": "How many days before a day without a value an earlier value may stand for it; left out, none may"},
            {"name": "formula", "type": "string", "label": "Chooses among the items: comparisons of a figure with a number, with and, or and brackets"},
            {"name": "metrics", "type": "json", "label": "For a formula: by item its figures and 'at', the day they were known, not after the start"},
            {"name": "action", "type": "string", "label": "What the block does", "options": list(ACTIONS)},
        ],
    }

    @only_what_is_said(keep=("series", "metrics"), beside=True)
    async def process(self, input_data: Any, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        params = params or {}
        try:
            said = one_call(input_data, params, TAKES)
            if said.get("action", "compare") != "compare":
                raise ValueError(f"there is no action {str(said['action'])[:40]!r}: compare")
            if self._source() is not None and said.get("series") is not None and params.get("series") is None:
                raise NotOneCall("the product wired its own source of past values; series are then its to say, beside the input")
            with localcontext() as exact:
                exact.prec = 60
                return await self._compare(said)
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc), "code": 400}
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}

    def _source(self) -> Optional[Callable[..., Any]]:
        """``history_source(item, start, end)``: the product's own function, plain or async. It answers as ``series`` holds an item."""
        found = self.get_dep("history_source") or self.config.get("history_source")
        return found if callable(found) else None

    async def _values(self, item: str, given: Dict[str, Any], start: date, end: date) -> _Series:
        source = self._source()
        if item in given:
            return _Series(item, given[item])
        if source is None:
            raise ValueError("no series was given for it")
        try:
            rows = source(item, start.isoformat(), end.isoformat())
            rows = await rows if inspect.isawaitable(rows) else rows
        except Exception as exc:  # noqa: BLE001 - its words may hold an address with a key: only the kind is told
            raise ValueError(f"the source of past values failed for it ({type(exc).__name__})") from None
        if not rows:
            raise ValueError("the source has no past values for it")
        return _Series(item, rows)

    async def _compare(self, said: Dict[str, Any]) -> Dict[str, Any]:
        given = said.get("series") or {}
        if not isinstance(given, dict):
            raise ValueError("series must be an object: the name of each item with its rows of date and value")
        if not given and self._source() is None:
            raise ValueError("series is required: the past values of the items and of the benchmark. No source of them is wired")
        benchmark = said.get("benchmark")
        if not isinstance(benchmark, str):
            raise ValueError("benchmark is required: the name of the series the items are held against")
        start, end = _date(said.get("start"), "start"), _date(said.get("end"), "end")
        if end <= start:
            raise ValueError(f"end ({end}) must be after start ({start})")
        back = said.get("max_days_back")
        if back is not None and (isinstance(back, bool) or not isinstance(back, int) or back < 1):
            raise ValueError("max_days_back must be a whole number of days, 1 or more")
        items = said.get("items")
        if items is None:
            items = [name for name in given if name != benchmark]
        if not isinstance(items, (list, tuple)) or not items or not all(isinstance(name, str) for name in items):
            raise ValueError("items is required: a list of the names of the items")
        items = list(dict.fromkeys(items))
        if benchmark in items:
            raise ValueError(f"{benchmark[:60]!r} is the benchmark and cannot be one of the items as well")
        formula, metrics = said.get("formula"), said.get("metrics") or None
        if formula is None and metrics is not None:
            raise ValueError("formula is required with metrics: without one they choose nothing")
        test = None if formula is None else read_formula(formula)
        if test is not None and not isinstance(metrics, dict):
            raise ValueError("metrics is required with a formula: by item its figures and at, the day they were known")

        first_wanted = start - timedelta(days=back or 0)
        series: Dict[str, _Series] = {}
        not_measured: List[Row] = []
        not_decided: List[Row] = []
        left_out: List[Row] = []
        why_no_benchmark = ""
        for name in (benchmark, *items):
            try:
                series[name] = await self._values(name, given, first_wanted, end)
                left_out += series[name].left_out
            except ValueError as exc:
                if name == benchmark:
                    why_no_benchmark = str(exc)
                else:
                    not_measured.append({"item": name, "why": str(exc)})

        out: Row = {"start": start.isoformat(), "end": end.isoformat()}
        against = series.get(benchmark)
        held: Row = {"item": benchmark, "return_pct": None}
        if against is not None:
            try:
                first, last = against.day(start, back), against.day(end, back)
                held.update(return_pct=_shown(against.change(first, last)), **against.ends(first, last))
            except ValueError as exc:
                why_no_benchmark = str(exc)
        if why_no_benchmark:
            held["why"] = why_no_benchmark

        rows: List[Row] = []
        returns: Dict[str, Decimal] = {}
        differences: Dict[str, Decimal] = {}
        for name in [n for n in items if n in series]:
            mine = series[name]
            chosen: Optional[bool] = True
            if test is not None:
                try:
                    chosen = _chosen(name, metrics, test, start)  # type: ignore[arg-type]
                except ValueError as exc:
                    chosen = None
                    not_decided.append({"item": name, "why": str(exc)})
            try:
                first, last = mine.day(start, back), mine.day(end, back)
                change = mine.change(first, last)
            except ValueError as exc:
                not_measured.append({"item": name, "why": str(exc), **({"chosen": chosen} if test is not None else {})})
                continue
            returns[name] = change
            row: Row = {"item": name, **({"chosen": chosen} if test is not None else {}), "return_pct": _shown(change), **mine.ends(first, last)}
            try:
                differences[name] = change - self._same_dates(mine, against, first, last, benchmark)
                row.update(benchmark_return_pct=_shown(against.change(first, last)), difference_points=_shown(differences[name]))  # type: ignore[union-attr]
            except ValueError as exc:
                row.update(benchmark_return_pct=None, difference_points=None, no_difference_because=str(exc))
            row["chosen_now"] = chosen
            rows.append(row)
        self._missing(rows, held, series, benchmark)
        taken = [row["item"] for row in rows if row.pop("chosen_now")]
        if not rows:
            raise ValueError("no item could be measured: " + "; ".join(f"{n['item'][:60]}: {n['why']}" for n in not_measured[:10]))
        if test is not None and len(not_decided) == len([n for n in items if n in series]):
            raise ValueError("the formula could be put to no item: " + "; ".join(f"{n['item'][:60]}: {n['why']}" for n in not_decided[:10]))

        own = [returns[name] for name in taken]
        apart = [differences[name] for name in taken if name in differences]
        out.update({
            "benchmark": held, "items": rows,
            "chosen": taken, "chosen_and_measured": len(own), "measured": len(rows), "asked": len(items),
            "average_return_pct": _shown(sum(own, Decimal(0)) / len(own)) if own else None,
            "winners": sum(r > 0 for r in own), "losers": sum(r < 0 for r in own), "unchanged": sum(r == 0 for r in own),
            "difference_points": _shown(sum(apart, Decimal(0)) / len(apart)) if apart else None, "difference_is_of": len(apart),
            "how": "each chosen item counts alike; a return is the change of the values given, so dividends, fees and tax count only as far as the values hold them; "
                   "winners and losers are items above and below nought; figures are rounded to four places at the end",
        })
        if test is not None:
            out["formula"] = formula
            out["average_return_of_all_measured_pct"] = _shown(sum(returns.values(), Decimal(0)) / len(returns))
        for name, found in (("not_measured", not_measured), ("not_decided", not_decided)):
            if found:
                out[name] = found
        if left_out:
            out.update(rows_left_out=left_out[:SHOWN], rows_left_out_count=len(left_out))
        whole = not (not_measured or not_decided or why_no_benchmark or len(apart) < len(own))
        return {"status": "success" if whole else "partial", **out}

    @staticmethod
    def _same_dates(mine: _Series, against: Optional[_Series], first: date, last: date, benchmark: str) -> Decimal:
        """The benchmark's return over the item's own two dates. ValueError says why there is none to compare with."""
        if against is None:
            raise ValueError(f"there are no values of {benchmark[:60]!r}")
        for word, one, other in (("in", mine.unit, against.unit), ("a series of", mine.basis, against.basis)):
            if one and other and one != other:
                raise ValueError(f"it is {word} {str(one)[:40]} and the benchmark {word} {str(other)[:40]}")
        for day in (first, last):
            if day not in against.values:
                raise ValueError(f"the benchmark has no value of {day}, the day this item's value is of")
        return against.change(first, last)

    @staticmethod
    def _missing(rows: List[Row], held: Row, series: Dict[str, _Series], benchmark: str) -> None:
        """The days between the two ends on which another series has a value and this one has none."""
        known = sorted({day for one in series.values() for day in one.values})
        for row in [*rows, *([held] if "from" in held else [])]:
            mine = series[row["item"]].values
            gone = [day.isoformat() for day in known if row["from"]["date"] < day.isoformat() < row["to"]["date"] and day not in mine]
            if gone:
                row.update(missing_dates=gone[:SHOWN], missing_dates_count=len(gone))
