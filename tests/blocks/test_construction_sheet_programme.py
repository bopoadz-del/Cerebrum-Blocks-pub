"""A programme in a plain sheet, through the construction container: what the sheet says, what it does not, and which
rows of two sheets are the same activity."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest
from openpyxl import Workbook

from tests.blocks.as_the_program import by_the_program
from app.blocks.primavera_parser import PrimaveraParserBlock
from app.containers.construction import ConstructionContainer
from tests.blocks.primavera_files import depot_xml, two_projects_xer

DAY = datetime(2030, 1, 7)


def _on(days):
    return DAY + timedelta(days=days)


@pytest.fixture
def container():
    made = ConstructionContainer()
    made.wire("primavera_parser", PrimaveraParserBlock())
    return made


@pytest.fixture
def sheet(tmp_path):
    def write(header, rows, name="now.xlsx", formats=None):
        book = Workbook()
        book.active.append(header)
        for row in rows:
            book.active.append(row)
        for column, form in (formats or {}).items():
            for cell in book.active[column][1:]:
                cell.number_format = form
        book.save(tmp_path / name)
        return str(tmp_path / name)
    return write


def _ask(container, given, **beside):
    return asyncio.run(container.process(by_the_program(given), {"action": "parse_primavera_schedule", **beside}))


def _compare(container, sheet, header, now, before, **beside):
    out = _ask(container, {"file_path": sheet(header, now), "baseline_file": sheet(header, before, "before.xlsx")}, **beside)
    assert out["status"] == "success", out
    return out


NUMBERED = ["WBS", "Activity Name", "Start", "Finish"]


def test_two_activities_under_one_wbs_number_are_both_compared(container, sheet):
    before = [["1.1", "Dig", _on(0), _on(5)], ["1.1", "Pour", _on(6), _on(10)], ["1.2", "Cure", _on(11), _on(20)]]
    now = [["1.1", "Dig", _on(0), _on(35)], ["1.1", "Pour", _on(6), _on(10)], ["1.2", "Cure", _on(11), _on(20)]]
    for rows in (now, now[::-1]):
        found = _compare(container, sheet, NUMBERED, rows, before)["delay_analysis"]
        assert found["total_delay_days"] == 30 and [d["activity_name"] for d in found["delayed_activities"]] == ["Dig"]
        assert found["new_activities"] == found["deleted_activities"] == []


@pytest.mark.parametrize("header", [["Activity Name", "Start", "Finish"], ["ID", "Activity Name", "Start", "Finish"], NUMBERED])
@pytest.mark.parametrize("late", [0, 30])
def test_one_row_more_on_top_moves_nothing(container, sheet, header, late):
    """Rows were matched by their place, or by a number that is only their place."""
    def rows(names, days=0):
        out = []
        for place, (name, start) in enumerate(names, start=1):
            row = [name, _on(start + days * (name == "Pour")), _on(start + 4 + days * (name == "Pour"))]
            out.append(([place] if header[0] == "ID" else [f"1.{place}"] if header[0] == "WBS" else []) + row)
        return out

    before = [("Dig", 0), ("Pour", 17), ("Cure", 25)]
    out = _compare(container, sheet, header, rows([("Survey", 0), *before], late), rows(before))
    found = out["delay_analysis"]
    assert found["total_delay_days"] == late and [a["name"] for a in found["new_activities"]] == ["Survey"] and found["deleted_activities"] == []
    assert bool(out["recovery_options"]) == bool(late)


def test_an_activity_id_that_stays_is_followed_through_a_new_name(container, sheet):
    header = ["Activity ID", "Activity Name", "Start", "Finish"]
    found = _compare(container, sheet, header, [["A10", "Dig to level 2", _on(3), _on(9)], ["A30", "Dig", _on(0), _on(1)]], [["A10", "Dig to level 1", _on(0), _on(5)]])["delay_analysis"]
    assert found["total_delay_days"] == 4 and [a["id"] for a in found["new_activities"]] == ["A30"]


def test_rows_that_nothing_tells_apart_are_named_and_not_compared(container, sheet):
    header = ["Activity Name", "Start", "Finish"]
    same = [["Pour slab", _on(0), _on(5)], ["Pour slab", _on(6), _on(9)]]
    found = _compare(container, sheet, header, [*same, ["Cure", _on(12), _on(15)]], [*same, ["Cure", _on(10), _on(13)]])["delay_analysis"]
    assert found["total_delay_days"] == 2 and found["activities_compared"] == 1
    assert len(found["not_told_apart"]) == 1 and "Pour slab" in found["not_told_apart"][0] and any("Pour slab" in n for n in found["notes"])
    # the number of the breakdown tells two of one name apart
    found = _compare(container, sheet, NUMBERED, [["1", "Pour slab", _on(3), _on(8)], ["1", "Cure", _on(9), _on(9)], ["2", "Pour slab", _on(6), _on(9)], ["2", "Cure", _on(9), _on(9)]],
                     [["1", "Pour slab", _on(0), _on(5)], ["1", "Cure", _on(9), _on(9)], ["2", "Pour slab", _on(6), _on(9)], ["2", "Cure", _on(9), _on(9)]])["delay_analysis"]
    assert found["total_delay_days"] == 3 and found["activities_compared"] == 4 and found["not_told_apart"] == []


def _floors(floors, numbers=lambda n, floor, at: n, late=0):
    """Formwork, Rebar and Pour on each floor, one behind the other, each row with a number of the given kind."""
    rows, n = [], 0
    for floor in floors:
        for at, name in enumerate(("Formwork", "Rebar", "Pour"), start=1):
            n += 1
            day = floor * 20 + at * 4 + late * (name == "Pour")
            rows.append([numbers(n, floor, at), name, _on(day), _on(day + 3)])
    return rows


@pytest.mark.parametrize("header,numbers", [
    ("Activity No", lambda n, floor, at: n), ("ID", lambda n, floor, at: n), ("Activity ID", lambda n, floor, at: f"A{n * 10 + 1000}"), ("WBS", lambda n, floor, at: f"1.{n}"),
])
@pytest.mark.parametrize("gone", ["row", "floor"])
def test_a_row_number_is_no_key_where_names_repeat(container, sheet, header, numbers, gone):
    """One row was taken out of four floors, nothing moved, and the answer was 4 days late: the rows were matched by number."""
    header = [header, "Activity Name", "Start", "Finish"]
    before = _floors((1, 2, 3, 4), numbers)
    left = _floors((1, 2, 3, 4)) if gone == "row" else _floors((1, 3, 4))
    if gone == "row":
        del left[4]
    now = [[numbers(n, 0, 0), *row[1:]] for n, row in enumerate(left, start=1)]
    out = _compare(container, sheet, header, now, before)
    found = out["delay_analysis"]
    assert found["total_delay_days"] is None and found["delayed_activities"] == [] and found["impact_assessment"] == "not known" and out["recovery_options"] == []
    assert found["not_compared_count"] == len(now) + len(before) == len(found["not_compared"])
    assert {(r["name"], r["delay_days"]) for r in found["not_compared"]} == {("Formwork", None), ("Rebar", None), ("Pour", None)}
    assert all(r["row"] and r["why"] for r in found["not_compared"]) and any("matched by name" in n for n in out["notes"])


def test_rows_whose_names_are_their_own_are_still_compared_beside_those_that_are_not(container, sheet):
    before = [*_floors((1, 2)), [7, "Power on", _on(60), _on(61)]]
    now = [*_floors((1, 2))[1:], [7, "Power on", _on(65), _on(66)]]
    found = _compare(container, sheet, ["ID", "Activity Name", "Start", "Finish"], [[n, *r[1:]] for n, r in enumerate(now, start=1)], before)["delay_analysis"]
    assert found["total_delay_days"] == 5 and {d["activity_name"] for d in found["delayed_activities"]} == {"Power on"} and found["activities_compared"] == 1
    assert {r["name"] for r in found["not_compared"]} == {"Formwork", "Rebar", "Pour"}


def test_a_number_that_stays_with_its_row_is_followed_where_names_repeat(container, sheet):
    """The number of the row that went is missing, so the others kept theirs; and the WBS of each floor stays."""
    header = ["Activity ID", "Activity Name", "Start", "Finish"]
    before, now = _floors((1, 2, 3), lambda n, floor, at: f"A{n}"), _floors((1, 2, 3), lambda n, floor, at: f"A{n}", late=2)
    del now[4]
    found = _compare(container, sheet, header, now, before)["delay_analysis"]
    assert found["total_delay_days"] == 2 and found["activities_compared"] == 8 and found["not_compared"] == []
    now, before = _floors((1, 2, 3), lambda n, floor, at: floor, late=2), _floors((1, 2, 3), lambda n, floor, at: floor)
    found = _compare(container, sheet, NUMBERED, now, before)["delay_analysis"]
    assert found["total_delay_days"] == 2 and found["activities_compared"] == 9
    # ... but a floor that went from the end can as well be one from the middle, with the numbers given anew
    found = _compare(container, sheet, NUMBERED, now[:6], before)["delay_analysis"]
    assert found["total_delay_days"] is None and found["not_compared_count"] == 15


def test_a_number_beside_another_wbs_is_no_key(container, sheet):
    header = ["ID", "WBS", "Activity Name", "Start", "Finish"]
    found = _compare(container, sheet, header, [[1, "2.1", "Dig", _on(9), _on(12)], [2, "1.1", "Lay", _on(1), _on(2)]], [[1, "1.1", "Cut", _on(0), _on(5)], [2, "2.1", "Dig", _on(8), _on(11)]])["delay_analysis"]
    assert [(d["activity_name"], d["delay_days"]) for d in found["delayed_activities"]] == [("Dig", 1)] * 2


def test_a_row_with_dates_and_no_name_is_named(container, sheet):
    out = _ask(container, {"file_path": sheet(["ID", "Activity Name", "Start", "Finish"], [[1, "Dig", _on(0), _on(5)], [2, None, _on(6), _on(9)], [3, " ", None, None]])}, include_details=True)
    assert [a["name"] for a in out["detailed_activities"]] == ["Dig"]
    (note,) = [n for n in out["notes"] if "no name" in n]
    assert note.startswith("1 row holds") and "row 3" in note and "2030-01-13" in note


def test_a_way_to_recover_gives_no_share_of_the_delay(container, sheet):
    header = ["Activity Name", "Start", "Finish"]
    out = _compare(container, sheet, header, [["Dig", _on(10), _on(15)]], [["Dig", _on(0), _on(5)]])
    assert out["delay_analysis"]["total_delay_days"] == 10 and len(out["recovery_options"]) == 3
    assert not any(isinstance(v, (int, float)) for option in out["recovery_options"] for v in option.values())


@pytest.mark.parametrize("before", [[["Dig", None, None], ["Pour", None, None]], [["Dig", "soon", ""], ["Pour", "later", 45000]], [["Other", _on(0), _on(5)]]])
def test_a_delay_that_cannot_be_known_is_not_0(container, sheet, before):
    out = _compare(container, sheet, ["Activity Name", "Start", "Finish"], [["Dig", _on(0), _on(5)], ["Pour", _on(6), _on(9)]], before)
    found = out["delay_analysis"]
    assert found["total_delay_days"] is None and found["impact_assessment"] == "not known" and out["recovery_options"] == []
    assert any("the delay is not known" in n for n in out["notes"])


def test_a_date_that_is_missing_or_unread_is_said(container, sheet):
    out = _compare(container, sheet, ["Activity Name", "Start", "Finish"], [["Dig", _on(0), _on(9)], ["Pour", _on(6), "to be agreed"]], [["Dig", _on(0), _on(5)], ["Pour", _on(6), _on(9)]])
    assert out["delay_analysis"]["total_delay_days"] == 4
    assert any("cannot be read" in n and "to be agreed" in n for n in out["notes"]) and any("1 of 2 activities have no start or no finish" in n for n in out["notes"])


@pytest.mark.parametrize("cells,form,read", [
    ([1, 0.5, 0], "0%", [100, 50, 0]), ([1, 0.255], "0.0%", [100, 25.5]), (["100%", "50 %", "0.5%"], None, [100, 50, 0.5]),
    ([100, 50, 1], None, [100, 50, 1]), ([1, 0.5, 0], None, [None, None, 0]), (["done", None, 250], None, [None, None, None]),
])
def test_a_percentage_is_the_one_the_cell_shows(container, sheet, cells, form, read):
    path = sheet(["Activity Name", "Start", "% Complete"], [[f"T{i}", _on(i), c] for i, c in enumerate(cells)], formats={"C": form} if form else None)
    out = _ask(container, {"file_path": path}, include_details=True)
    assert [a["percent_complete"] for a in out["detailed_activities"]] == read
    if None in read and cells[0] != "done":
        assert any("percentage" in n and "cannot be read" in n for n in out["notes"])


@pytest.mark.parametrize("heading,cell,form,days,given", [
    ("Duration (weeks)", 2, None, None, (2, "weeks")), ("Duration", "4h", None, None, (4, "hours")), ("Duration (hrs)", 40, None, None, (40, "hours")),
    ("Duration", "10 days", None, 10, (10, "days")), ("Original Duration (d)", 7.5, None, 7.5, (7.5, "days")), ("Duration", "3 wks?", None, None, (3, "weeks")),
    ("Duration", 6, '0" wks"', None, (6, "weeks")), ("Duration (weeks)", "5d", None, 5, (5, "days")), ("Duration", "2 mons", None, None, (2, "months")),
    ("Duration", "5 edays", None, None, (5, "elapsed days")), ("Duration", "a while", None, None, (None, None)), ("Duration", -3, None, None, (None, None)),
    ("Duration", "1,200 h", None, None, (1200, "hours")), ("Duration", 10, None, 10, (10, None)), ("Duration (hours)", 0, None, 0, (0, "hours")),
])
def test_a_duration_keeps_its_unit(container, sheet, heading, cell, form, days, given):
    path = sheet(["Activity Name", heading], [["Dig", cell]], formats={"B": form} if form else None)
    out = _ask(container, {"file_path": path}, include_details=True)
    (row,) = out["detailed_activities"]
    assert (row["duration"], (row["duration_given"], row["duration_unit"])) == (days, given)
    assert days == 10 and given[1] or days is not None and given[1] or any("duration" in n for n in out["notes"])


def test_the_hours_and_days_of_the_project_turn_them_into_days(container, sheet):
    path = sheet(["Activity Name", "Duration"], [["Dig", "20h"], ["Pour", "2 weeks"]])
    for given, beside in (({"hours_per_day": 10, "work_weekdays": [6, 0, 1, 2, 3, 4]}, {}), ({}, {"hours_per_day": 10, "work_weekdays": [6, 0, 1, 2, 3, 4]})):
        out = _ask(container, {"file_path": path, **given}, include_details=True, **beside)
        assert [a["duration"] for a in out["detailed_activities"]] == [2, 12]
    for wrong in ({"hours_per_day": 0}, {"hours_per_day": "ten"}, {"work_weekdays": [7]}, {"work_weekdays": 5}):
        assert _ask(container, {"file_path": path}, **wrong)["status"] == "error"


@pytest.mark.parametrize("texts,read", [
    (["13/01/2030", "02/01/2030"], ["2030-01-13", "2030-01-02"]), (["01/13/2030", "01/02/2030"], ["2030-01-13", "2030-01-02"]),
    (["12-Jan-30 A", "Mon 14 Jan 2030"], ["2030-01-12", "2030-01-14"]), (["13/01/2030", "01/14/2030", "01/02/2030"], ["2030-01-13", "2030-01-14", ""]),
    (["31/02/2030", "2030-02-31"], ["", ""]),
])
def test_a_date_in_words_is_read_one_way_in_one_sheet(container, sheet, texts, read):
    path = sheet(["Activity Name", "Start"], [[f"T{i}", t] for i, t in enumerate(texts)])
    out = _ask(container, {"file_path": path}, include_details=True)
    got = {a["name"]: a["start"][:10] for a in out["detailed_activities"]}
    assert [got[f"T{i}"] for i in range(len(texts))] == read
    assert "" not in read or any("not read" in n or "cannot be read" in n for n in out["notes"])


def test_the_columns_of_the_plan_are_read_and_not_those_beside_it(container, sheet):
    path = sheet(["Resource ID", "Baseline Start", "Activity ID", "WBS", "Activity Name", "Start", "Weekend work", "Finish", "Status", "% Complete"],
                 [["R1", _on(-9), "A10", "1.1", "Dig", _on(0), "no", _on(5), "In progress", 40]])
    (row,) = _ask(container, {"file_path": path}, include_details=True)["detailed_activities"]
    assert (row["id"], row["wbs"], row["name"], row["start"][:10], row["finish"][:10], row["percent_complete"], row["status"]) == (
        "A10", "1.1", "Dig", "2030-01-07", "2030-01-12", 40, "In progress")


# --- what the program says and what the request says -----------------------------------------------------------------


@pytest.mark.parametrize("given,beside", [
    ({"action": "health_check"}, {}), ({"file_path": "other.xml"}, {}), ({"project": "SOUTH"}, {"project": "NORTH"}), ({"hours_per_day": 8}, {"hours_per_day": 10}),
    ({"include_details": True}, {"include_details": False}),
])
def test_where_the_two_differ_the_call_is_refused(container, sheet, given, beside):
    path = sheet(["Activity Name", "Start"], [["Dig", _on(0)]])
    out = _ask(container, given, file_path=path, **beside)
    assert out["status"] == "error" and next(iter(given)) in out["error"] and "differ" in out["error"]


@pytest.mark.parametrize("inside", [True, False])
def test_a_field_counts_wherever_it_stands(container, tmp_path, inside):
    path = tmp_path / "depot.xml"
    path.write_bytes(depot_xml())
    said = {"file_path": str(path), "include_details": True, "project": "DEPOT"}
    out = _ask(container, said) if inside else _ask(container, {}, **said)
    assert out["status"] == "success" and len(out["detailed_activities"]) == 4
    said = {"planned_percent": 50, "actual_percent": 40, "reporting_period": "May"}
    out = asyncio.run(container.process({"action": "progress_tracker", **by_the_program(said)} if inside else {}, {"action": "progress_tracker", **({} if inside else said)}))
    assert out["reporting_period"] == "May" and out["overall_progress"]["variance_percent"] == -10


@pytest.mark.parametrize("inside", [True, False])
def test_one_project_of_a_xer_with_several_is_named(container, tmp_path, inside):
    path = tmp_path / "two.xer"
    path.write_text(two_projects_xer(), encoding="utf-8")
    asked = _ask(container, {"file_path": str(path)})
    assert asked["status"] == "error" and "SOUTH" in asked["error"]
    out = _ask(container, {"file_path": str(path), **({"project": "SOUTH"} if inside else {})}, include_details=True, **({} if inside else {"project": "SOUTH"}))
    assert out["status"] == "success", out
    assert [(a["id"], a["duration"]) for a in out["detailed_activities"]] == [("A", 16), ("B", 8)]  # the north has 24 and 16


# --- nothing is cut in silence ---------------------------------------------------------------------------------------


def test_all_milestones_are_there_and_a_cut_list_says_so(container, sheet):
    rows = [[f"Work {i}", 3, _on(i)] for i in range(114)] + [[f"Handover {i}", 1, _on(200 + i)] for i in range(50)] + [["Power on", 0, _on(400)], ["Restart of the finishes", 9, _on(401)]]
    path = sheet(["Activity Name", "Duration (days)", "Start"], rows)
    out = _ask(container, {"file_path": path}, include_details=True)
    assert [m["name"] for m in out["milestones"]] == [f"Handover {i}" for i in range(50)] + ["Power on"]
    assert len(out["detailed_activities"]) == 50 and any("50 of 166" in n for n in out["notes"])
    seen = [a["name"] for offset in range(0, 166, 50) for a in _ask(container, {"file_path": path}, include_details=True, details_offset=offset)["detailed_activities"]]
    assert len(seen) == len(set(seen)) == 166 and len(_ask(container, {"file_path": path}, include_details=True, details_limit=0)["detailed_activities"]) == 166


def test_a_claim_does_not_rest_on_a_comparison_that_failed(container, sheet):
    header = ["Activity Name", "Start", "Finish"]
    now, bare = sheet(header, [["Dig", _on(0), _on(5)]]), sheet(header, [["Dig", None, None]], "before.xlsx")
    ask = lambda **files: asyncio.run(container.process({**by_the_program(files), "delay_events": [{"description": "Late access", "delay_days": 3}]}, {"action": "claims_builder"}))  # noqa: E731
    assert "could not be compared" in ask(schedule_file=now, baseline_file=bare)["error"]
    assert ask(schedule_file=now, baseline_file="nowhere.xlsx")["status"] == "error"
