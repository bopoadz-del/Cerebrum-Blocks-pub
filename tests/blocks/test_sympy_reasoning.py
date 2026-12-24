"""sympy_reasoning: a bill against benchmarks and drawings, and a plain expression. The figures are worked by hand."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.blocks import get_block
from app.blocks.sympy_reasoning import SymPyReasoningBlock

FOLDER = Path(__file__).resolve().parents[2] / "block_registry" / "sympy_reasoning"

BILL = [
    {"item_key": "c30", "description": "Concrete C30", "quantity": 100, "unit": "m3", "rate": 300, "currency": "SAR"},
    {"description": "Rebar 500", "quantity": 40, "unit": "t", "unit_cost": 3000},
]
BENCHMARKS = {"c30": {"avg_cost": 240, "std_dev": 25}, "rebar_500": {"avg_cost": 3200}}


def _run(given, params=None):
    return asyncio.run(SymPyReasoningBlock().process(given, params))


def test_the_bill_against_its_benchmarks():
    out = _run({"boq_data": BILL, "historical_benchmarks": BENCHMARKS})
    assert out["status"] == "success" and (out["items_analyzed"], out["items_compared"]) == (2, 2)
    concrete, rebar = out["variances"]
    # (300 - 240) / 240 = 25%, 60 / 25 = 2.4 deviations, 60 x 100 = 6,000
    assert (concrete["variance_pct"], concrete["z_score"], concrete["cost_impact"], concrete["severity"]) == (25.0, 2.4, 6000.0, "critical")
    # (3000 - 3200) / 3200 = -6.25%, -200 x 40 = -8,000; no spread is given, so no z-score is made up
    assert (rebar["variance_pct"], rebar["z_score"], rebar["cost_impact"], rebar["severity"]) == (-6.25, None, -8000.0, "low")
    assert [(i["item_key"], i["cost_impact"], i["direction"], i["currency"]) for i in out["cost_impacts"]] == [
        ("rebar_500", -8000.0, "under", ""), ("c30", 6000.0, "over", "SAR")]
    (advice,) = out["recommendations"]
    assert advice["severity"] == "critical" and "25.0% over benchmark" in advice["recommendation"]
    assert advice["statistics"] == {"mean_variance_pct": 9.38, "std_variance_pct": 15.62}
    assert "actual" in out["formulas"]["variance_pct"]


@pytest.mark.parametrize("drawn,rate,pct,worth,severity", [(130, 300, 30.0, 9000.0, "high"), ({"qty": 88, "unit": "m3"}, 12.5, -12.0, -150.0, "medium")])
def test_the_bill_against_the_drawing(drawn, rate, pct, worth, severity):
    out = _run({"boq_data": [{**BILL[0], "rate": rate}], "drawing_data": {"c30": drawn}})
    (row,) = out["variances"]
    assert (row["variance_pct"], row["cost_impact"], row["severity"], row["unit"]) == (pct, worth, severity, "m3")
    (advice,) = out["recommendations"]
    assert "drawings show" in advice["recommendation"] and "benchmark" not in advice["recommendation"]
    assert not any("tender" in a.lower() for a in advice["action_items"])


def test_both_sides_of_one_item_and_what_was_left_out():
    bill = [BILL[0], {"item_key": "door", "quantity": 4, "rate": 900}, {"item_key": "paint", "rate": 11}]
    out = _run({"boq_data": bill, "drawing_data": {"c30": 120}, "historical_benchmarks": {**BENCHMARKS, "paint": {"avg_cost": 10}}})
    assert [(v["item_key"], v["source"]) for v in out["variances"]] == [("c30", "cost_vs_benchmark"), ("paint", "cost_vs_benchmark"), ("c30", "bill_vs_drawing")]
    left = [(n["item_key"], n["reason"]) for n in out["not_compared"]]
    assert [key for key, _ in left] == ["door", "paint", "paint"] and "no benchmark and no drawing" in left[0][1]
    assert "no cost impact" in left[1][1] and "in the bill and not on the drawings" in left[2][1]
    assert next(v for v in out["variances"] if v["item_key"] == "paint")["cost_impact"] is None


def test_an_item_that_only_one_side_has_is_named():
    """500 t of steel on the drawings and not in the bill were not named anywhere."""
    out = _run({"boq_data": [BILL[0], {"item_key": "door", "quantity": 4, "rate": 900}], "drawing_data": {"c30": 120, "steel": {"qty": 500, "unit": "t"}, "kerb": 40, "grass": None},
                "historical_benchmarks": {"door": {"avg_cost": 900}}})
    left = {n["item_key"]: n["reason"] for n in out["not_compared"]}
    assert left == {"door": "it is in the bill and not on the drawings", "steel": "it is on the drawings (500 t) and not in the bill",
                    "kerb": "it is on the drawings (40) and not in the bill", "grass": "it is on the drawings and not in the bill"}
    none = _run({"boq_data": [{"item_key": "door", "quantity": 4}], "drawing_data": {"steel": 500}})
    assert none["status"] == "error" and "steel: it is on the drawings (500) and not in the bill" in none["error"]
    # without drawings there is nothing an item could be missing from
    assert _run({"boq_data": [BILL[0]], "historical_benchmarks": BENCHMARKS})["not_compared"] == []


def test_a_cost_of_nothing_is_a_figure_and_a_missing_one_is_not():
    free = _run({"boq_data": [{"item_key": "c30", "unit_cost": 0, "rate": 99, "quantity": 1}], "historical_benchmarks": BENCHMARKS})
    assert (free["variances"][0]["actual_cost"], free["variances"][0]["variance_pct"]) == (0.0, -100.0)
    missing = _run({"boq_data": [{"item_key": "c30", "quantity": 1}], "historical_benchmarks": BENCHMARKS})
    assert missing["status"] == "error" and "no unit cost" in missing["error"]


def test_money_is_exact_to_the_cent():
    # (1.005 - 1) x 1 is half a cent and rounds up; as binary floats it is 0.00499... and is lost
    out = _run({"boq_data": [{"item_key": "a", "unit_cost": 1.005, "quantity": 1}], "historical_benchmarks": {"a": {"avg_cost": 1}}})
    assert out["variances"][0]["cost_impact"] == 0.01
    # (33.35 - 33.33) x 4,500 = 90
    out = _run({"boq_data": [{"item_key": "a", "unit_cost": "33.35", "quantity": "4,500"}], "historical_benchmarks": {"a": {"avg_cost": 33.33}}})
    assert out["variances"][0]["cost_impact"] == 90.0


@pytest.mark.parametrize("given", [
    {}, None, 12345, "   ", {"text": "  ", "input": " "}, {"boq_data": []}, {"boq_data": BILL}, {"historical_benchmarks": BENCHMARKS},
    {"boq_data": BILL, "historical_benchmarks": {"door": {"avg_cost": 5}}}, {"boq_data": BILL, "drawing_data": {}}, {"expression": "   "},
])
def test_nothing_to_compare_is_refused(given):
    out = _run(given)
    assert out["status"] == "error" and out["error"].strip() and "variances" not in out


@pytest.mark.parametrize("given,says", [
    ({"boq_data": "bill"}, "must be a list"),
    ({"boq_data": [5]}, "must be a list"),
    ({"boq_data": [{"quantity": 5}], "drawing_data": {"a": 1}}, "item 1 of boq_data has no item_key"),
    ({"boq_data": BILL, "historical_benchmarks": [1]}, "historical_benchmarks must be an object"),
    ({"boq_data": BILL, "historical_benchmarks": {"c30": 240}}, "must be an object with avg_cost"),
    ({"boq_data": BILL, "historical_benchmarks": {"c30": {"avg_cost": 0}}}, "avg_cost of c30 must be more than 0"),
    ({"boq_data": BILL, "historical_benchmarks": {"c30": {"avg_cost": 5, "std_dev": -1}}}, "std_dev of c30 must be at least 0"),
    ({"boq_data": [{**BILL[0], "rate": "dear"}], "historical_benchmarks": BENCHMARKS}, "rate of c30 must be a number"),
    ({"boq_data": [{**BILL[0], "rate": True}], "historical_benchmarks": BENCHMARKS}, "rate of c30 must be a number"),
    ({"boq_data": [{**BILL[0], "rate": float("nan")}], "historical_benchmarks": BENCHMARKS}, "rate of c30 must be a number"),
    ({"boq_data": [{**BILL[0], "quantity": -5}], "drawing_data": {"c30": 5}}, "quantity of c30 must be at least 0"),
    ({"boq_data": BILL[:1], "drawing_data": {"c30": {"qty": 130, "unit": "t"}}}, "the bill is in m3 and the drawing in t"),
    ({"boq_data": BILL[:1], "historical_benchmarks": {"c30": {"avg_cost": 80, "currency": "USD"}}}, "the bill is in SAR and its benchmark in USD"),
])
def test_bad_input_is_refused_by_name(given, says):
    out = _run(given)
    assert out["status"] == "error" and says in out["error"], out


def test_a_threshold_is_read_and_a_wrong_one_refused():
    given = {"boq_data": BILL, "historical_benchmarks": BENCHMARKS}
    assert _run(given, {"variance_threshold_pct": 5})["high_variance_count"] == 1
    assert [v["severity"] for v in _run(given, {"variance_threshold_pct": 5})["variances"]] == ["critical", "medium"]
    assert _run(given, {"variance_threshold_pct": None}) == _run(given)  # None is nothing said
    for wrong in (-1, "wide", True):
        assert _run(given, {"variance_threshold_pct": wrong})["status"] == "error"


@pytest.mark.parametrize("text,value", [
    ("(18.4 - 16) * 2850", 6840), ("(18.4−16)×2850", 6840), ("0.1 + 0.2", 0.3), ("1,250 / 8", 156.25), ("2 ** 10", 1024), ("-7 // 2", -4),
    ("17 % 5", 2), ("123456789012345 * 3", 370370367037035), ("1.5e3 + 1", 1501),
])
def test_an_expression_is_worked_exactly(text, value):
    out = _run({"expression": text})
    assert out["status"] == "success" and out["value"] == value


@pytest.mark.parametrize("text", ["__import__('os')", "2 ** 100", "9**9**9", "1 / 0", "(3 + ", "x + 1", "1e999", "(-8) ** 0.5", "()", "3 4", 5, ["1+1"], "1+" * 300 + "1"])
def test_an_expression_that_is_no_arithmetic_is_refused(text):
    out = _run({"expression": text})
    assert out["status"] == "error" and out["error"].strip() and "value" not in out


def test_a_bill_worked_undone_and_worked_again_gives_the_same_total():
    """A chain: raise one rate, take it back, and the worth of every variance is what it was."""
    given = {"boq_data": BILL, "historical_benchmarks": BENCHMARKS, "drawing_data": {"c30": 130, "rebar_500": 50}}

    def worth(rate):
        rows = _run({**given, "boq_data": [{**BILL[0], "rate": rate}, BILL[1]]})["cost_impacts"]
        return round(sum(r["cost_impact"] for r in rows), 2)

    # 6,000 - 8,000 on cost; 30 x 300 + 10 x 3,000 on quantity
    assert worth(300) == 37000.0
    assert worth(310) == 7000 - 8000 + 9300 + 30000
    assert worth(300) == 37000.0


# ── found by a second pair of eyes ─────────────────────────────────────


@pytest.mark.parametrize("expression", ["12,5 + 1", "2 * 0,250", "1250,000 / 2", "1,2,3"])
def test_a_decimal_comma_is_not_read_ten_times_too_large(expression):
    """ "12,5 + 1" was answered 126."""
    out = _run({"expression": expression})
    assert out["status"] == "error" and "comma" in out["error"]


def test_a_comma_that_groups_thousands_is_read():
    assert _run({"expression": "1,250 + 1"})["value"] == 1251
    assert _run({"expression": "(2,500,000.50 - 0.5) / 1,000"})["value"] == 2500


@pytest.mark.parametrize("figure", ["1,5", "1e400", "1e999999999", "3/4", "1_0"])
def test_a_figure_no_bill_holds_is_refused(figure):
    """ "1,5" was read as 15, "1e400" broke the block and "1e999999999" never came back."""
    bill = [{"item_key": "a", "quantity": figure, "rate": 10}]
    assert _run({"boq_data": bill, "historical_benchmarks": {"a": {"avg_cost": 8}}})["status"] == "error"


def test_an_expression_too_large_or_too_small_to_state_is_refused():
    assert _run({"expression": "1e308 * 1e308"})["status"] == "error"
    assert _run({"expression": "1e-300 * 1e-300"})["status"] == "error"


def test_one_unit_in_two_spellings_is_one_unit():
    out = _run({"boq_data": [{"item_key": "a", "quantity": 100, "unit": "m³", "rate": 10}], "drawing_data": {"a": {"qty": 110, "unit": "m3"}}})
    assert (out["variances"][0]["variance_pct"], out["variances"][0]["cost_impact"]) == (10.0, 100.0)


# ── found by a third pair of eyes ──────────────────────────────────────


def _lines(*lines, unit="m3"):
    return [{"item_key": "c30", "unit": unit, "rate": 300, **line} for line in lines]


def test_lines_of_one_item_are_held_against_the_drawings_together():
    """Two lines of 50 against 100 on the drawings were each called 100% short."""
    level = _run({"boq_data": _lines({"quantity": 50}, {"quantity": 50}), "drawing_data": {"c30": 100}})
    (row,) = level["variances"]
    assert (row["boq_quantity"], row["variance_pct"], row["cost_impact"], row["item_numbers"]) == (100, 0, 0, [1, 2])
    assert (level["items_compared"], level["recommendations"], level["cost_impacts"]) == (2, [], [])
    # 40 + 25.5 + 14.5 = 80 against 100: 25% more, 20 x 300 = 6,000
    short = _run({"boq_data": _lines({"quantity": 40}, {"quantity": "25.5", "unit": "cum"}, {"quantity": 14.5}), "drawing_data": {"c30": {"qty": 100, "unit": "m³"}}})
    assert (short["variances"][0]["variance_pct"], short["variances"][0]["cost_impact"]) == (25, 6000)
    assert "80 in 3 lines" in short["recommendations"][0]["recommendation"]


def test_lines_known_by_their_words_and_by_their_key_are_one_item():
    bill = [{"description": "Rebar 500", "quantity": 10, "unit": "t", "rate": 3000}, {"item_key": "rebar_500", "quantity": 30, "unit": "tonnes", "rate": 3000}]
    (row,) = _run({"boq_data": bill, "drawing_data": {"rebar_500": {"qty": 50, "unit": "MT"}}})["variances"]
    assert (row["boq_quantity"], row["variance_pct"], row["cost_impact"]) == (40, 25, 30000)


@pytest.mark.parametrize("bill,says", [
    (_lines({"quantity": 50}, {"quantity": 5, "unit": "t"}), "in m3 and in t"),
    (_lines({"quantity": 50}, {}), "not every one has a quantity"),
])
def test_lines_that_make_no_total_are_not_compared_and_said(bill, says):
    out = _run({"boq_data": bill, "drawing_data": {"c30": 100}})
    assert out["status"] == "error" and says in out["error"] and "items 1, 2" in out["error"]


@pytest.mark.parametrize("second", [{"rate": 310}, {"rate": None}, {"currency": "USD"}])
def test_lines_at_two_prices_have_a_variance_and_no_worth(second):
    out = _run({"boq_data": _lines({"quantity": 50, "currency": "SAR"}, {"quantity": 30, **second}), "drawing_data": {"c30": 100}})
    (row,) = out["variances"]
    assert (row["variance_pct"], row["cost_impact"], row["rate"]) == (25, None, None)
    assert "not one rate for all" in out["not_compared"][0]["reason"]


@pytest.mark.parametrize("cost,avg,std,severity,z", [
    (200, 100, 300, "high", 0.333),  # 100% over, well inside the benchmark's own spread: it was high in one place and LOW in the other
    (109, 100, 1, "medium", 9.0),    # 9% over and nine deviations out: nothing was said
    (91, 100, 1, "medium", -9.0),
    (115, 100, 30, "medium", 0.5),
    (70, 100, 10, "critical", -3.0),
    (103, 100, 2, "low", 1.5),
])
def test_one_variance_has_one_severity(cost, avg, std, severity, z):
    out = _run({"boq_data": [{"item_key": "a", "quantity": 5, "rate": cost}], "historical_benchmarks": {"a": {"avg_cost": avg, "std_dev": std}}})
    (row,) = out["variances"]
    assert (row["severity"], row["z_score"], out["cost_impacts"][0]["severity"]) == (severity, z, severity)
    assert [r["severity"] for r in out["recommendations"]] == ([] if severity == "low" else [severity])
    for advice in out["recommendations"]:
        assert advice["recommendation"].startswith(severity.upper())
        assert ("Escalate to Project Director" in advice["action_items"]) == (severity in ("high", "critical") and cost > avg)
        assert any("spread" in a for a in advice["action_items"]) == (abs(z) <= 1)
    assert out["high_variance_count"] == (severity in ("high", "critical"))


@pytest.mark.parametrize("one,other,same", [("m³", "cum", True), ("m3", "Cu.M", True), ("sqm", "m²", True), ("No.", "nr", True), ("MT", "tonnes", True), ("LM", "m", True),
                                            ("m3", "m2", False), ("t", "kg", False), ("cuft", "cum", False), ("bag", "nr", False)])
def test_one_unit_under_two_names_is_one_unit(one, other, same):
    given = {"boq_data": [{"item_key": "a", "quantity": 100, "unit": one, "rate": 10}], "drawing_data": {"a": {"qty": 110, "unit": other}},
             "historical_benchmarks": {"a": {"avg_cost": 8, "unit": other}}}
    out = _run(given)
    assert len(out.get("variances", [])) == (2 if same else 0), out
    if not same:
        assert one in out["error"] and other in out["error"]


def test_a_large_quantity_is_written_with_every_digit():
    out = _run({"boq_data": [{"item_key": "a", "quantity": 1234567, "rate": 1}], "drawing_data": {"a": 2234567.5}})
    assert "2,234,567.5" in out["recommendations"][0]["recommendation"] and "1,234,567 (" in out["recommendations"][0]["recommendation"]


# ── the adapter, the card and the folder alone ─────────────────────────


def _adapter():
    spec = importlib.util.spec_from_file_location("sympy_reasoning_adapter", FOLDER / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


def test_the_adapter_and_the_store_give_the_same_twice_in_a_row():
    given = {"boq_data": BILL, "historical_benchmarks": BENCHMARKS}
    run = _adapter()
    first = run(input=given, variance_threshold_pct=5)
    assert first["status"] == "success" and first == run(input=given, variance_threshold_pct=5)
    stored = asyncio.run(get_block("sympy_reasoning")().execute(given, {"variance_threshold_pct": 5}))
    assert stored["status"] == "success" and stored["result"] == first
    assert run(expression="1.5 * 4")["value"] == 6
    assert run()["status"] == run(input=None)["status"] == run(input=5)["status"] == "error"


def test_the_card_says_what_the_code_takes_and_gives():
    card = json.loads((FOLDER / "block.json").read_text(encoding="utf-8"))
    assert card["version"] == SymPyReasoningBlock.version and {i["name"] for i in card["inputs"]} == {"input", "variance_threshold_pct"}
    out = {**_run({"boq_data": BILL, "historical_benchmarks": BENCHMARKS}), **_run({"expression": "1+1"})}
    assert set(out) - {"status", "expression"} <= {o["name"] for o in card["outputs"]}


def test_the_folder_works_alone_in_an_empty_place(tmp_path):
    shutil.copytree(FOLDER, tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    code = """
import json, os, sys
os.chdir(sys.argv[1]); sys.path.insert(0, "part")
import block
out = [block.run(input=json.loads(sys.argv[2])), block.run(expression="2 * 3"), block.run()]
print(json.dumps({"out": out, "others": [m for m in sys.modules if m.split(".")[0] in ("app", "block_registry")]}))
"""
    given = json.dumps({"boq_data": BILL, "historical_benchmarks": BENCHMARKS})
    done = subprocess.run([sys.executable, "-I", "-c", code, str(tmp_path), given], capture_output=True, text=True, check=True)
    got = json.loads(done.stdout)
    assert got["others"] == [] and got["out"][0]["variances"][0]["variance_pct"] == 25 and got["out"][1]["value"] == 6
    assert got["out"][2]["status"] == "error"


@pytest.mark.parametrize("currency,quantity,rate,average,worth", [
    ("KWD", 101, "1.250", "1.245", 0.505),  # 101 x 0.005
    ("KWD", 1, "12.345", "12.300", 0.045),
    (" kwd ", 3, "7.125", "7.000", 0.375),
    ("BHD", 1, "0.254", "0.250", 0.004),  # two decimals made it 0, and the line was missing from cost_impacts
    ("OMR", 1, "0.2505", "0.2500", 0.001),  # half of the last step goes up
    ("JPY", 3, "10.5", "10", 2.0),  # 1.5 yen
    ("CLF", 1, "1.00015", "1", 0.0002),
    ("USD", 1, "12.345", "12.300", 0.05),
    ("USD", 3, "7.125", "7.000", 0.38),
])
def test_a_cost_impact_has_the_decimals_of_its_currency(currency, quantity, rate, average, worth):
    line = {"item_key": "k", "quantity": quantity, "rate": rate, "currency": currency}
    out = _run({"boq_data": [line], "historical_benchmarks": {"k": {"avg_cost": average}}})
    assert out["variances"][0]["cost_impact"] == out["cost_impacts"][0]["cost_impact"] == worth
    assert currency.strip().upper() in out["formulas"]["cost_impact_rounding"] and "notes" not in out
    # the same money, worked from the drawings: the quantity is one more than the bill's
    out = _run({"boq_data": [{**line, "quantity": 2, "rate": "1.255"}], "drawing_data": {"k": 3}})
    assert out["variances"][0]["cost_impact"] == {"KWD": 1.255, "BHD": 1.255, "OMR": 1.255, "JPY": 1.0, "CLF": 1.255, "USD": 1.26}[currency.strip().upper()]


@pytest.mark.parametrize("rate,direction", [("0.254", "over"), ("0.246", "under")])
@pytest.mark.parametrize("currency", ["USD", None])
def test_a_cost_impact_too_small_for_its_money_is_listed_and_told(currency, rate, direction):
    lines = [{"item_key": "k", "quantity": 1, "rate": rate, "currency": currency}, {"item_key": "even", "quantity": 1, "rate": 5, "currency": currency}]
    out = _run({"boq_data": lines, "historical_benchmarks": {"k": {"avg_cost": "0.250"}, "even": {"avg_cost": 5}}})
    assert [(i["item_key"], i["cost_impact"], i["direction"]) for i in out["cost_impacts"]] == [("k", 0.0, direction)]
    assert len(out["notes"]) == 1 and "0.004" in out["notes"][0] and "2 decimals" in out["notes"][0]


def test_the_decimals_of_a_currency_are_the_stores():
    from app.core import money_steps
    from block_registry.sympy_reasoning import bill_check

    named = money_steps._NONE | money_steps._THREE | money_steps._FOUR
    assert set(bill_check._DECIMALS) == named and all(bill_check._decimals(c) == money_steps.decimals(c) for c in [*named, "USD", "SAR", "kwd"])
