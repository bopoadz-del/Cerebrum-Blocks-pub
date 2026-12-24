"""stock_position: every figure here is worked out by hand from the list beside it."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

LIST = [
    {"SKU": "A", "Shop": "north", "On Hand": 6, "Reorder Point": 24, "Safety Stock": 12, "Sold per day": 8, "Last Count": 40, "Current Count": 6},
    {"SKU": "B", "Shop": "north", "On Hand": "600", "Reorder Point": 50, "Safety Stock": 20, "Sold per day": 2, "Last Count": 590, "Current Count": 600},
    {"SKU": "C", "Shop": "south", "On Hand": 45, "Reorder Point": 10, "Safety Stock": 5, "Sold per day": 0, "Last Count": 45, "Current Count": 45},
    {"SKU": "D", "Shop": "south", "On Hand": -4, "Reorder Point": 10, "Safety Stock": 5, "Sold per day": 2, "Last Count": 20, "Current Count": 35},
    {"SKU": "E", "Shop": "south", "On Hand": 63, "Reorder Point": 30, "Safety Stock": 15, "Sold per day": 12, "Last Count": 66, "Current Count": 63},
]
COLUMNS = {"item": "SKU", "place": "Shop", "daily_sales": "Sold per day"}


def run(**words):
    spec = importlib.util.spec_from_file_location("adapter_stock_position", ROOT / "block_registry" / "stock_position" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run(**words)


def refused(says, **words):
    with pytest.raises(RuntimeError, match=says):
        run(**words)


def items(marked):
    return [m["item"] for m in marked]


def test_the_list_by_hand():
    told = run(rows=LIST, columns=COLUMNS, cover_low_days=7, cover_high_days=120, count_difference_percent=20)
    at = {p["item"]: p for p in told["positions"]}
    # 6/8 = 0.75; 600/2 = 300; 63/12 = 5.25
    assert [at[i]["days_of_cover"] for i in "ABCDE"] == [0.75, 300.0, None, None, 5.25]
    # 6-40 = -34, 34/40 = 85 %; 10/590 = 1.69 %; 0; 35-20 = 15, 75 %; -3/66 = -4.55 %
    assert [at[i]["count_difference"] for i in "ABCDE"] == [-34, 10, 0, 15, -3]
    assert [at[i]["count_difference_percent"] for i in "ABCDE"] == [-85.0, 1.69, 0.0, 75.0, -4.55]
    marked = {name: items(found) for name, found in told["marked"].items()}
    assert marked == {
        "negative_stock": ["D"], "at_or_below_reorder_point": ["A", "D"], "at_or_below_safety_stock": ["A", "D"], "no_sales": ["C"],
        "cover_low": ["A", "E"], "cover_high": ["B"], "count_difference": ["A", "D"],
    }
    assert at["D"]["not_worked_out"] == {"days_of_cover": "the stock is below zero"}
    assert at["C"]["not_worked_out"] == {"days_of_cover": "nothing is sold"}
    assert told["not_marked"] == told["left_out"] == told["columns_not_read"] == []


def test_without_the_users_limits_there_are_figures_and_no_marks_by_them():
    told = run(rows=LIST, columns=COLUMNS)
    assert told["limits"] == {} and len(told["not_marked"]) == 3
    assert not any(told["marked"][name] for name in ("cover_low", "cover_high", "count_difference"))
    assert told["positions"][0]["days_of_cover"] == 0.75 and items(told["marked"]["at_or_below_reorder_point"]) == ["A", "D"]


@pytest.mark.parametrize("on_hand,level,at_or_below", [(10, 10, True), (10.01, 10, False), (0, 0, True), ("9.99", "10", True)])
def test_at_the_level_is_at_it(on_hand, level, at_or_below):
    row = run(rows=[{"item": "a", "on_hand": on_hand, "reorder_point": level, "safety_stock": level}])["positions"][0]
    assert row["at_or_below_reorder_point"] is row["at_or_below_safety_stock"] is at_or_below


def test_a_limit_is_compared_with_the_unrounded_figure():
    rows = [{"item": "a", "on_hand": 7.004, "daily_sales": 1}, {"item": "b", "on_hand": 7, "daily_sales": 1}]
    told = run(rows=rows, cover_low_days=7)
    assert [p["days_of_cover"] for p in told["positions"]] == [7.0, 7.0] and items(told["marked"]["cover_low"]) == ["b"]


def test_every_row_left_out_is_named_with_its_number():
    rows = [{"item": "a", "on_hand": 1}, {"item": "", "on_hand": 5}, {"item": "c", "place": "x"}, {"item": "d", "on_hand": "1,200"}, None, "text",
            {"item": None, "on_hand": " "}, {"item": "h", "on_hand": float("nan")}, {"item": "i", "on_hand": True}]
    told = run(rows=rows)
    assert told["used"] == 1 and told["rows"] == 9
    left = {r["row"]: r["why"] for r in told["left_out"]}
    assert sorted(left) == [2, 3, 4, 5, 6, 7, 8, 9]
    assert left[2] == "no item" and left[3] == "no on_hand" and "1,200" in left[4] and left[7] == "the row is empty"
    assert next(r for r in told["left_out"] if r["row"] == 3)["place"] == "x"


def test_what_a_row_lacks_is_said_and_the_rest_is_worked_out():
    told = run(rows=[{"item": "a", "on_hand": 30, "daily_sales": "n/a", "safety_stock": 40, "last_count": 0, "current_count": 5, "colour": "red"},
                     {"item": "b", "on_hand": 30, "daily_sales": -2, "reorder_point": 5, "last_count": -1, "current_count": 5}])
    a, b = told["positions"]
    assert a["at_or_below_safety_stock"] is True and a["at_or_below_reorder_point"] is None and a["count_difference"] == 5
    assert "n/a" in a["not_worked_out"]["days_of_cover"] and a["not_worked_out"]["at_or_below_reorder_point"] == "no reorder_point"
    assert a["not_worked_out"]["count_difference_percent"] == "the last count was 0" and a["place"] is None
    assert "below zero (-2)" in b["not_worked_out"]["days_of_cover"] and "below zero (-1)" in b["not_worked_out"]["count_difference"]
    assert told["columns_not_read"] == ["colour"]


def test_one_item_in_two_places_is_two_and_twice_in_one_place_is_said():
    rows = [{"item": "a", "place": "x", "on_hand": 1}, {"item": "a", "place": "y", "on_hand": 2}, {"item": "a", "place": "x", "on_hand": 3}]
    told = run(rows=rows)
    assert [p["on_hand"] for p in told["positions"]] == [1, 2, 3]
    assert told["listed_more_than_once"] == [{"item": "a", "place": "x", "rows": [1, 3]}]


def test_what_cannot_be_a_call_is_refused():
    one = [{"item": "a", "on_hand": 1}]
    for nothing in (None, [], "", {}, 5):
        refused("rows is required", input={"rows": nothing})
    refused("rows is required")
    refused("none of the 7 rows.*and 2 more", rows=[{"item": "a"}] * 7)
    refused("no row has the heading 'Qty'", rows=one, columns={"on_hand": "Qty"})
    refused("no field stock", rows=one, columns={"stock": "on_hand"})
    refused("on_hand stands under", rows=[{"item": "a", "on_hand": 1, "On Hand": 2}])
    refused("columns must say", rows=one, columns=["item"])
    for limits in ({"cover_low_days": -1}, {"cover_low_days": "soon"}, {"count_difference_percent": 0}, {"cover_low_days": 9, "cover_high_days": 9}, {"cover_high_days": True}):
        refused(next(iter(limits)), rows=one, **limits)


def test_the_products_limit_is_not_the_requests_to_change():
    refused("cover_low_days", input={"rows": LIST, "columns": COLUMNS, "cover_low_days": 1}, cover_low_days=7)
    assert run(input={"rows": LIST, "columns": COLUMNS}, cover_low_days=7)["limits"] == {"cover_low_days": 7}


@pytest.mark.parametrize("figure,says", [("1e999999", "too large"), ("1e-300", "too small")])
def test_a_figure_that_is_no_quantity(figure, says):
    told = run(rows=[{"item": "a", "on_hand": figure}, {"item": "b", "on_hand": 5, "daily_sales": figure}])
    assert says in told["left_out"][0]["why"] and says in told["positions"][0]["not_worked_out"]["days_of_cover"]
