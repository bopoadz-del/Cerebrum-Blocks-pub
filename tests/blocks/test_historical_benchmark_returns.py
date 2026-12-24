"""historical_benchmark: returns of chosen items against a benchmark, worked out by hand; nothing filled in, nothing known too late."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

from app.blocks.historical_benchmark import HistoricalBenchmarkBlock, chart_rows

ROOT = Path(__file__).resolve().parents[2]
START, END = "2026-01-02", "2026-06-30"


def rows(*pairs):
    return [{"date": day, "value": value} for day, value in pairs]


#: over the half year: north 50 -> 60 is +20 %, south 80 -> 72 is -10 %, east 10 -> 10 is 0, the index 400 -> 420 is +5 %
SERIES = {
    "north": rows((START, 50), ("2026-03-31", 55), (END, 60)),
    "south": rows((START, 80), ("2026-03-31", 75), (END, 72)),
    "east": rows((START, 10), ("2026-03-31", 11), (END, 10)),
    "index": rows((START, 400), ("2026-03-31", 410), (END, 420)),
}
CALL = {"series": SERIES, "benchmark": "index", "start": START, "end": END}


def ask(given, params=None, **config):
    return asyncio.run(HistoricalBenchmarkBlock(config=config).process(given, params or {}))


def by_name(out):
    return {row["item"]: row for row in out["items"]}


def why(out, field="not_measured"):
    return {row["item"]: row["why"] for row in out.get(field, [])}


def test_the_returns_the_average_the_winners_and_the_difference():
    out = ask(CALL)
    assert out["status"] == "success"
    assert {n: (r["return_pct"], r["benchmark_return_pct"], r["difference_points"]) for n, r in by_name(out).items()} == {
        "north": (20.0, 5.0, 15.0), "south": (-10.0, 5.0, -15.0), "east": (0.0, 5.0, -5.0)}
    # (20 - 10 + 0) / 3 = 3.3333; less 5 = -1.6667
    assert (out["average_return_pct"], out["difference_points"], out["difference_is_of"]) == (3.3333, -1.6667, 3)
    assert (out["winners"], out["losers"], out["unchanged"]) == (1, 1, 1)
    assert out["benchmark"] == {"item": "index", "return_pct": 5.0, "from": {"date": START, "value": 400.0}, "to": {"date": END, "value": 420.0}}
    assert by_name(out)["north"]["from"] == {"date": START, "value": 50.0}


def test_only_the_items_that_are_named_count():
    out = ask({**CALL, "items": ["north", "south"]})
    assert (out["average_return_pct"], out["asked"], out["chosen"]) == (5.0, 2, ["north", "south"])


@pytest.mark.parametrize("figures,pct", [((3, 4), 33.3333), ((0.1, 0.3), 200.0), ((1000000, 999999), -0.0001), (("7", "7.00"), 0.0), ((3, 0), -100.0)])
def test_a_return_is_exact_and_rounded_at_the_end(figures, pct):
    out = ask({**CALL, "series": {"a": rows((START, figures[0]), (END, figures[1])), "index": SERIES["index"]}})
    assert out["items"][0]["return_pct"] == pct and str(out["items"][0]["return_pct"]) != "-0.0"


# -- a day without a value ---------------------------------------------------


def test_a_missing_day_is_said_and_never_filled_in():
    series = {**SERIES, "south": rows(("2026-01-05", 80), (END, 72))}
    out = ask({**CALL, "series": series})
    assert out["status"] == "partial" and START in why(out)["south"] and "max_days_back" in why(out)["south"]
    assert (out["chosen_and_measured"], out["average_return_pct"]) == (2, 10.0)  # (20 + 0) / 2


def test_an_earlier_value_stands_only_as_far_back_as_is_said_and_its_day_is_named():
    series = {**SERIES, "south": rows(("2025-12-30", 90), ("2026-01-05", 80), (END, 72))}
    assert "nor of the 2 days before" in why(ask({**CALL, "series": series, "max_days_back": 2}))["south"]
    row = by_name(ask({**CALL, "series": series, "max_days_back": 3}))["south"]
    assert (row["from"], row["return_pct"]) == ({"date": "2025-12-30", "value": 90.0}, -20.0)
    # the index has no value of that day: over other dates it is not held against it
    assert row["difference_points"] is None and "2025-12-30" in row["no_difference_because"]


def test_item_and_benchmark_are_compared_over_the_same_two_days():
    """The source took the 126th value from the end of each, which is another day where one of them has a gap."""
    index = rows(("2025-12-30", 300), (START, 400), (END, 420))
    series = {"south": rows(("2025-12-30", 90), (END, 72)), "index": index}
    row = by_name(ask({**CALL, "series": series, "max_days_back": 3}))["south"]
    assert (row["return_pct"], row["benchmark_return_pct"], row["difference_points"]) == (-20.0, 40.0, -60.0)


def test_the_days_between_that_one_series_lacks_are_named():
    series = {**SERIES, "north": rows((START, 50), (END, 60))}
    row = by_name(ask({**CALL, "series": series}))["north"]
    assert (row["missing_dates"], row["missing_dates_count"], row["return_pct"]) == (["2026-03-31"], 1, 20.0)
    assert "missing_dates" not in by_name(ask(CALL))["north"]


def test_a_short_history_is_no_half_year():
    """The source took the first value there was, however late, and called it six months."""
    out = ask({**CALL, "series": {**SERIES, "new": rows(("2026-06-01", 10), (END, 20))}, "max_days_back": 5})
    assert "new" in why(out) and "new" not in by_name(out)


def test_one_value_for_both_ends_is_no_period():
    out = ask({**CALL, "start": "2026-06-29", "max_days_back": 100, "series": {**SERIES, "index": rows(("2026-06-28", 1), ("2026-06-29", 2), (END, 4)), "a": rows(("2026-06-01", 5))}})
    assert "both ends" in why(out)["a"]


# -- rows that are none ------------------------------------------------------


@pytest.mark.parametrize("row,word", [
    ({"date": "2026-02-02", "value": None}, "without a value"), ({"date": "2026-02-02", "value": "dear"}, "must be a number"), ({"date": "soon", "value": 5}, "must be a date"),
    ({"date": "2026-02-02", "value": float("nan")}, "must be a number"), ({"date": "2026-02-02", "value": -5}, "below nought"), ({"date": "2026-02-02", "value": True}, "must be a number"),
    ({"date": "2026-02-02", "value": 5, "close": 6}, "another close"), ("2026-02-02;5", "no row"), ({"value": 5}, "date is required")])
def test_a_row_that_is_none_is_named(row, word):
    out = ask({**CALL, "series": {**SERIES, "north": [*SERIES["north"], row]}})
    assert word in out["rows_left_out"][0]["why"] and out["rows_left_out"][0]["row"] == 4 and by_name(out)["north"]["return_pct"] == 20.0


def test_two_values_of_one_day_are_none():
    out = ask({**CALL, "series": {**SERIES, "north": [*SERIES["north"], {"date": END, "value": 61}]}})
    assert "two different values" in out["rows_left_out"][0]["why"] and END in why(out)["north"]
    assert ask({**CALL, "series": {**SERIES, "north": [*SERIES["north"], {"date": END, "value": 60.0}]}})["status"] == "success"


def test_from_nought_there_is_no_return():
    assert "is nought" in why(ask({**CALL, "series": {**SERIES, "north": rows((START, 0), (END, 5))}}))["north"]


# -- the benchmark -----------------------------------------------------------


def test_without_the_benchmark_the_returns_stand_and_no_difference_is_given():
    out = ask({**CALL, "series": {k: v for k, v in SERIES.items() if k != "index"}})
    assert out["status"] == "partial" and out["benchmark"] == {"item": "index", "return_pct": None, "why": "no series was given for it"}
    assert (out["average_return_pct"], out["difference_points"], out["difference_is_of"]) == (3.3333, None, 0)


def test_two_currencies_or_two_kinds_of_value_have_no_difference():
    given = {"north": {"values": SERIES["north"], "unit": "SAR", "basis": "close"}, "index": {"values": SERIES["index"], "unit": "USD"}}
    row = by_name(ask({**CALL, "series": given}))["north"]
    assert row["return_pct"] == 20.0 and row["difference_points"] is None and "SAR" in row["no_difference_because"] and "USD" in row["no_difference_because"]
    given["index"] = {"values": SERIES["index"], "unit": "SAR", "basis": "with dividends"}
    assert "with dividends" in by_name(ask({**CALL, "series": given}))["north"]["no_difference_because"]


# -- chosen by a formula -----------------------------------------------------

METRICS = {
    "north": {"at": "2025-12-31", "pe_ratio": 12, "debt": 0.4, "growth": -1},
    "south": {"at": START, "pe_ratio": 18, "debt": 0.9, "growth": 2},
    "east": {"at": "2025-12-31", "pe_ratio": 30, "debt": 0.1, "growth": 3},
}


@pytest.mark.parametrize("formula,chosen", [
    ("pe_ratio < 20", ["north", "south"]), ("PE_Ratio<20 AND debt<0.5", ["north"]), ("pe_ratio < 20 and debt < 0.5 or growth >= 3", ["north", "east"]),
    ("growth >= 3 or pe_ratio < 20 and debt < 0.5", ["north", "east"]), ("(growth >= 3 or pe_ratio < 20) and debt < 0.5", ["north", "east"]),
    ("(growth >= 2 or pe_ratio < 15) and debt > 0.5", ["south"]), ("growth = -1", ["north"]), ("growth == 2", ["south"]), ("debt != .1", ["north", "south"]), ("pe_ratio <= 12.0", ["north"]),
    ("pe_ratio > 100", [])])
def test_a_formula_chooses(formula, chosen):
    out = ask({**CALL, "formula": formula, "metrics": METRICS})
    assert out["status"] == "success" and out["chosen"] == chosen
    assert out["average_return_of_all_measured_pct"] == 3.3333  # also of those that were not chosen
    if not chosen:
        assert (out["average_return_pct"], out["winners"], out["losers"]) == (None, 0, 0)


def test_the_average_is_of_the_chosen_and_the_difference_is_theirs():
    out = ask({**CALL, "formula": "pe_ratio < 20", "metrics": METRICS})
    assert (out["average_return_pct"], out["difference_points"], out["winners"], out["losers"]) == (5.0, 0.0, 1, 1)
    assert [r["chosen"] for r in out["items"]] == [True, True, False]


def test_figures_of_a_later_day_choose_nothing():
    """The source chose by today's figures and called what followed a test of the past."""
    late = {**METRICS, "north": {**METRICS["north"], "at": "2026-06-30"}}
    out = ask({**CALL, "formula": "pe_ratio < 20", "metrics": late})
    assert out["status"] == "partial" and "nobody could have chosen" in why(out, "not_decided")["north"] and out["chosen"] == ["south"]
    undated = {**METRICS, "north": {"pe_ratio": 1}}
    assert "of which day" in why(ask({**CALL, "formula": "pe_ratio < 20", "metrics": undated}), "not_decided")["north"]
    assert ask({**CALL, "formula": "pe_ratio < 20", "metrics": {n: {**m, "at": END} for n, m in METRICS.items()}})["status"] == "error"


def test_a_figure_that_is_not_there_decides_nothing_unless_it_does_not_matter():
    """The source put 1000 for a price ratio it did not have, and 1 for a debt."""
    less = {**METRICS, "north": {"at": START, "pe_ratio": 12}}
    assert why(ask({**CALL, "formula": "pe_ratio < 20 and debt < 0.5", "metrics": less}), "not_decided") == {"north": "its metrics do not hold debt"}
    assert ask({**CALL, "formula": "pe_ratio < 20 or debt < 0.5", "metrics": less})["chosen"] == ["north", "south", "east"]
    assert ask({**CALL, "formula": "pe_ratio > 15 and debt < 0.5", "metrics": less})["chosen"] == ["east"]


@pytest.mark.parametrize("formula", ["cheap", "pe_ratio <", "< 20", "pe_ratio < 20 and", "pe_ratio < 20 debt < 1", "(pe_ratio < 20", "pe_ratio < 20)", "pe_ratio < debt", "pe_ratio ~ 20",
                                     "pe_ratio < 20.5.1", "pe_ratio < 20 plus", "and < 3", "()", "__import__('os')", "pe_ratio < 1e400"])
def test_a_formula_that_cannot_be_read_is_refused(formula):
    """The source read it as one that chooses nothing."""
    out = ask({**CALL, "formula": formula, "metrics": METRICS})
    assert out["status"] == "error" and "formula" in out["error"], out


# -- who says what -----------------------------------------------------------


@pytest.mark.parametrize("lacks,word", [("series", "series is required"), ("benchmark", "benchmark is required"), ("start", "start is required"), ("end", "end is required")])
def test_what_is_missing_is_asked_for_by_name(lacks, word):
    for blank in ({}, {lacks: None}, {lacks: ""}):
        out = ask({**{k: v for k, v in CALL.items() if k != lacks}, **blank})
        assert out["status"] == "error" and word in out["error"], out


@pytest.mark.parametrize("more,word", [
    ({"end": START}, "must be after"), ({"start": "January"}, "must be a date"), ({"max_days_back": 0}, "max_days_back"), ({"max_days_back": 1.5}, "max_days_back"), ({"max_days_back": True}, "max_days_back"),
    ({"items": ["index"]}, "cannot be one of the items"), ({"items": "north"}, "items is required"), ({"items": ["west"]}, "no series was given"), ({"series": [1]}, "must be an object"),
    ({"formula": "pe_ratio < 1"}, "metrics is required"), ({"metrics": METRICS}, "formula is required"), ({"action": "lookup"}, "no action"), ({"benchmrk": "x"}, "did you mean 'benchmark'"),
    ({"item": "concrete"}, "there is no field 'item'")])
def test_what_is_wrong_is_refused_by_name(more, word):
    out = ask({**CALL, **more})
    assert out["status"] == "error" and word in out["error"], out


def test_what_the_product_says_holds():
    assert ask({k: v for k, v in CALL.items() if k != "start"}, {"start": START})["average_return_pct"] == 3.3333
    out = ask(CALL, {"start": "2026-03-31"})
    assert out["status"] == "error" and "start" in out["error"]


# -- a source the product wired ----------------------------------------------


def test_a_wired_source_is_asked_for_the_items_and_the_days():
    asked = []

    async def source(item, start, end):
        asked.append((item, start, end))
        return SERIES.get(item)

    given = {"items": ["north", "west"], "benchmark": "index", "start": START, "end": END, "max_days_back": 2}
    out = ask(given, history_source=source)
    assert asked == [("index", "2025-12-31", END), ("north", "2025-12-31", END), ("west", "2025-12-31", END)]
    assert by_name(out)["north"]["difference_points"] == 15.0 and "no past values" in why(out)["west"]
    refused = ask(CALL, history_source=source)
    assert refused["status"] == "error" and "beside the input" in refused["error"]
    assert ask({}, CALL, history_source=source)["average_return_pct"] == 3.3333


def test_a_source_that_fails_is_told_by_its_kind_and_not_by_its_words():
    def source(item, start, end):
        if item == "north":
            raise ConnectionError("https://prices.example/?key=abcdef")
        return SERIES[item]

    out = ask({"items": ["north", "south"], "benchmark": "index", "start": START, "end": END}, history_source=source)
    assert "ConnectionError" in why(out)["north"] and "abcdef" not in str(out) and out["average_return_pct"] == -10.0


def test_a_providers_chart_answer_is_read_by_the_day_at_the_exchange():
    """23:00 UTC on 1 January is the morning of the 2nd at an exchange ten hours ahead; the source took the 1st."""
    first, last = 1767308400, 1782770400  # 2026-01-01T23:00Z and 2026-06-29T22:00Z
    chart = {"chart": {"result": [{"meta": {"gmtoffset": 36000, "currency": "AUD"}, "timestamp": [first, 1767394800, last], "indicators": {"quote": [{"close": [50, None, 60]}]}}]}}
    assert [r["date"] for r in chart_rows(chart)["values"]] == [START, "2026-01-03", END]
    out = ask({**CALL, "series": {"north": chart, "index": SERIES["index"]}})
    assert out["items"][0]["return_pct"] == 20.0 and out["items"][0]["unit"] == "AUD" and "2026-01-03 came without a value" in out["rows_left_out"][0]["why"]
    del chart["chart"]["result"][0]["meta"]["gmtoffset"]
    assert "time zone" in why(ask({**CALL, "series": {**SERIES, "north": chart}}))["north"]


# -- the block's own doors ---------------------------------------------------


def test_the_adapter_answers_and_no_rate_is_held():
    path = ROOT / "block_registry" / "historical_benchmark" / "block.py"
    spec = importlib.util.spec_from_file_location("adapter_historical_benchmark", path)
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    assert adapter.run(**CALL)["average_return_pct"] == 3.3333
    with pytest.raises(RuntimeError, match="there is no field 'item'"):
        adapter.run(item="concrete", unit="m3")
    assert not (path.parent / "kunitrates").exists()
