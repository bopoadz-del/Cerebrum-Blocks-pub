"""The critical path as Primavera works it out: calendars, constraints, progress, and the answer set against the file.

Every figure is worked out by hand from the calendar beside it, or by ``primavera_search``, which shares no code with
the block."""

from __future__ import annotations

import asyncio
import random
from datetime import date, timedelta

import pytest

from tests.blocks.as_the_program import by_the_program
from app.blocks.cpm_engine import CpmEngineBlock
from app.blocks.primavera_parser import PrimaveraParserBlock
from block_registry.primavera.kprimavera import answer, critical
from block_registry.primavera.kprimavera.clock import moment
from block_registry.primavera.kprimavera.programme import open_schedule
from tests.blocks import primavera_search as search
from tests.blocks.primavera_files import EIGHT, clndr_data, depot_xml, table

FIVE = {d: EIGHT for d in (2, 3, 4, 5, 6)}  # Monday to Friday, 8 to 12 and 13 to 17
SEVEN = {d: EIGHT for d in range(1, 8)}
SIX = {d: EIGHT for d in range(1, 7)}
FIELDS = ("target_drtn_hr_cnt", "remain_drtn_hr_cnt", "total_float_hr_cnt", "act_start_date", "act_end_date", "early_start_date",
          "early_end_date", "cstr_type", "cstr_date", "driving_path_flag")
KEYS = dict(zip(("days", "left", "float", "begun", "done", "early_start", "early_finish", "held", "held_at", "longest"), FIELDS))


def xer(tasks, links=(), data_date="2026-03-02 08:00", calendars=None, project=None, options=None, extra=()):
    """A .xer of small tasks: code -> days, kind, calendar and any of ``KEYS``. Days and floats are of eight hours."""
    calendars = calendars or {1: clndr_data(FIVE)}
    number = {code: i for i, code in enumerate(tasks, start=1)}
    rows = []
    for code, t in tasks.items():
        given = {"left": t["days"] if not t.get("done") else 0, **t}
        cells = [given.get(k, "") for k in KEYS]
        cells[:3] = [c if c == "" else c * 8 for c in cells[:3]]
        status = "TK_Complete" if t.get("done") else "TK_Active" if t.get("begun") else "TK_NotStart"
        rows.append([number[code], 1, t.get("calendar", 1), code, f"Work {code}", t.get("kind", "TT_Task"), status, *cells])
    project = {"proj_id": 1, "proj_short_name": "P", "clndr_id": 1, "last_recalc_date": data_date, **(project or {})}
    lines = table("PROJECT", list(project), [list(project.values())])
    lines += table("CALENDAR", ["clndr_id", "clndr_name", "day_hr_cnt", "clndr_data"], [[i, f"C{i}", 8, d] for i, d in calendars.items()])
    lines += table("SCHEDOPTIONS", ["proj_id", *options], [[1, *options.values()]]) if options else []
    lines += table("TASK", ["task_id", "proj_id", "clndr_id", "task_code", "task_name", "task_type", "status_code", *FIELDS], rows)
    lines += table("TASKPRED", ["task_id", "pred_task_id", "pred_type", "lag_hr_cnt"],
                   [[number[after], number[before], f"PR_{kind}", lag * 8] for before, after, kind, lag in links])
    return "\n".join([*lines, *extra, "%E"])


def worked(content, **given):
    out = answer("critical_path", {"content": content, **given})
    assert out["status"] == "ok", out
    return out, {a["id"]: a for a in out["activities"]}


def dates(a):
    return a["start"], a["finish"]


def engine(**given):
    return asyncio.run(CpmEngineBlock().process(by_the_program(given)))


def parse(tmp_path, content, **given):
    path = tmp_path / "plan.xer"
    path.write_text(content, encoding="utf-8")
    return asyncio.run(PrimaveraParserBlock().process(by_the_program({"file_path": str(path), **given})))


# ---------- work under way ----------
UNDER_WAY = {"A": {"days": 10, "begun": "2026-03-02 08:00", "done": "2026-03-13 17:00"},
             "B": {"days": 10, "begun": "2026-03-09 08:00", "done": "2026-03-20 17:00"},
             "C": {"days": 15, "left": 13, "begun": "2026-03-18 08:00", "float": 0},
             "D": {"days": 5, "float": 0}}
AFTER = [("A", "B", "FS", 0), ("B", "D", "FS", 0), ("C", "D", "FS", 0)]


def test_work_under_way_runs_from_the_data_date_over_what_remains(tmp_path):
    """C has 13 days left from Monday 23 March: to Wednesday 8 April. D takes five more, to Wednesday 15 April."""
    content = xer(UNDER_WAY, AFTER, data_date="2026-03-23 08:00")
    out, by = worked(content)
    assert out["critical_path"] == ["C", "D"] == out["longest_path"] and out["project_finish"] == "2026-04-15"
    assert dates(by["C"]) == ("2026-03-18", "2026-04-08") and dates(by["D"]) == ("2026-04-09", "2026-04-15")
    assert by["C"]["remaining_start"] == "2026-03-23" and by["C"]["remaining_duration"] == 13
    assert (by["B"]["status"], by["B"]["critical"], by["B"]["total_float"], *dates(by["B"])) == ("complete", False, None, "2026-03-09", "2026-03-20")
    assert (out["data_date"], out["project_start"]["date"]) == ("2026-03-23", "2026-03-02")
    parsed = parse(tmp_path, content)
    assert parsed["critical_path"] == ["C", "D"] and parsed["cpm"]["project_finish"] == "2026-04-15"
    whole = engine(action="compute", text=content)["result"]
    assert whole["critical_path"] == ["C", "D"] and whole["project_finish"] == "2026-04-15"


def test_a_programme_under_way_on_a_six_day_week_and_a_lag_that_has_run_out():
    """Data date Thursday 12 March. Dig has 4 days left: Thu, Sun, Mon, Tue (17th). Pipe may start 6 days after dig
    started on the 5th; five of them (5, 8, 9, 10, 11) are gone, so one remains: it starts Sunday 15 and takes 3 days."""
    sunday_to_thursday = clndr_data({d: EIGHT for d in (1, 2, 3, 4, 5)})
    tasks = {"dig": {"days": 9, "left": 4, "begun": "2026-03-05 08:00"}, "pipe": {"days": 3}, "test": {"days": 1}}
    links = [("dig", "pipe", "SS", 6), ("pipe", "test", "FS", 0), ("dig", "test", "FS", 0)]
    out, by = worked(xer(tasks, links, "2026-03-12 08:00", {1: sunday_to_thursday}))
    assert dates(by["pipe"]) == ("2026-03-15", "2026-03-17") and dates(by["dig"]) == ("2026-03-05", "2026-03-17")
    assert by["test"]["start"] == "2026-03-18" and out["critical_path"] == ["dig", "pipe", "test"]


@pytest.mark.parametrize("options,finish,critical_path,floats", [
    ({"sched_retained_logic": "Y", "sched_progress_override": "N"}, "2026-03-20", ["base", "walls"], (0, 0)),
    ({"sched_retained_logic": "N", "sched_progress_override": "Y"}, "2026-03-13", ["base"], (0, 2)),
])
def test_work_out_of_order_waits_or_goes_on_as_the_file_asks(options, finish, critical_path, floats):
    """Walls started before base was finished. At Monday 9 March base has 5 days left and walls 5: one after the other
    by retained logic; side by side by progress override, where walls (3 left) have two days to spare."""
    left = 5 if options["sched_retained_logic"] == "Y" else 3
    tasks = {"base": {"days": 8, "left": 5, "begun": "2026-03-04 08:00"}, "walls": {"days": 6, "left": left, "begun": "2026-03-05 08:00"}}
    out, by = worked(xer(tasks, [("base", "walls", "FS", 0)], "2026-03-09 08:00", options=options))
    assert out["project_finish"] == finish and out["critical_path"] == critical_path
    assert (by["base"]["total_float"], by["walls"]["total_float"]) == floats


@pytest.mark.parametrize("change,given,reason", [
    ({"C": {**UNDER_WAY["C"], "left": ""}}, {}, "C has started and the file does not say how much"),
    ({}, {"project_start": "2026-04-01"}, "from its data date"), ({}, {"data_date": "2026-03-30"}, "2026-03-23"),
])
def test_progress_that_cannot_be_placed_is_refused(change, given, reason):
    out = answer("critical_path", {"content": xer({**UNDER_WAY, **change}, AFTER, "2026-03-23 08:00"), **given})
    assert out["status"] == "refused" and reason in out["reason"], out


def test_a_file_under_way_without_a_data_date_asks_for_it():
    bare = xer(UNDER_WAY, AFTER, data_date="")
    asked = answer("critical_path", {"content": bare})
    assert asked["status"] == "refused" and "data_date" in asked["reason"]
    assert worked(bare, data_date="2026-03-23")[0]["project_finish"] == "2026-04-15"
    started = {**UNDER_WAY, "C": {**UNDER_WAY["C"], "begun": ""}}
    text = xer(started, AFTER, "2026-03-23 08:00").replace("TK_NotStart", "TK_Active", 1)
    assert "no actual start" in answer("critical_path", {"content": text})["reason"]


def test_the_people_of_started_work_stand_on_its_real_dates():
    """C: 24 hours worked from the 18th to the 20th, 104 left from the 23rd over 13 days; not a word of 2 March."""
    crew = table("RSRC", ["rsrc_id", "rsrc_name", "rsrc_type"], [[1, "Fitter", "RT_Labor"]])
    hours = lambda fields, row: [*crew, *table("TASKRSRC", ["task_id", "rsrc_id", *fields], [row])]
    told = xer(UNDER_WAY, AFTER, "2026-03-23 08:00", extra=hours(["target_qty", "remain_qty", "act_reg_qty"], [3, 1, 120, 104, 24]))
    out = answer("manpower", {"content": told})
    assert out["status"] == "ok" and out["total_man_hours"] == 128 and out["people_on_busiest_day"] == 1
    assert out["busiest_date"] == "2026-03-18" and [p["man_hours"] for p in out["periods"]] == [0, 0, 24, 40, 40, 24]
    untold = answer("manpower", {"content": xer(UNDER_WAY, AFTER, "2026-03-23 08:00", extra=hours(["target_qty"], [3, 1, 128]))})
    assert untold["periods"][0]["man_hours"] == 0 and "how many hours were worked so far on C" in " ".join(untold["notes"])


# ---------- calendars ----------
def test_each_activity_runs_on_its_own_calendar():
    """Ten days of five a week end Friday 13 March; eleven of seven a week end Thursday 12. The first is critical."""
    both = {1: clndr_data(FIVE), 2: clndr_data(SEVEN)}
    out, by = worked(xer({"A5": {"days": 10}, "B7": {"days": 11, "calendar": 2}}, calendars=both))
    assert out["critical_path"] == ["A5"] and (by["A5"]["finish"], by["B7"]["finish"]) == ("2026-03-13", "2026-03-12")
    assert by["B7"]["total_float"] == 1
    # one day more on the seven-day week, and a second day of it on six: all three end on the 13th
    three = {**both, 3: clndr_data(SIX)}
    out, by = worked(xer({"A5": {"days": 10}, "B7": {"days": 12, "calendar": 2}, "C6": {"days": 11, "calendar": 3}}, calendars=three))
    assert set(out["critical_path"]) == {"A5", "B7", "C6"} and {a["finish"] for a in by.values()} == {"2026-03-13"}


@pytest.mark.parametrize("other,finish", [
    ({"2026-03-03": [("08:00", "12:00")]}, "2026-03-04"),  # half a day on Tuesday: 8 + 4 + 4 hours
    ({"2026-03-03": [("08:00", "20:00")]}, "2026-03-03"),  # a long one: 8 + 8
    ({"2026-03-02": [("08:00", "10:00")], "2026-03-03": [("08:00", "10:00")]}, "2026-03-05"),  # 2 + 2 + 8 + 4
])
def test_a_day_with_other_hours_counts_what_is_worked_on_it(other, finish):
    content = xer({"A": {"days": 2}}, calendars={1: clndr_data(FIVE, other)})
    out, by = worked(content)
    assert dates(by["A"]) == ("2026-03-02", finish) and by["A"]["duration"] == 2
    listed = answer("read", {"content": content})["calendars"][0]
    assert set(listed["days_with_other_hours"]) == set(other)


def test_a_lag_runs_on_the_calendar_the_file_names():
    """Two days after Thursday 5 March: on five days a week the next starts Tuesday 10; on seven, Monday 9 (Saturday and
    Sunday have passed); around the clock 16 hours end on Friday morning."""
    tasks = {"A": {"days": 4, "calendar": 2}, "B": {"days": 1}}
    for name, start in (("rcal_Successor", "2026-03-10"), ("rcal_Predecessor", "2026-03-09"), ("rcal_24Hour", "2026-03-06")):
        _out, by = worked(xer(tasks, [("A", "B", "FS", 2)], calendars={1: clndr_data(FIVE), 2: clndr_data(SEVEN)},
                              options={"sched_calendar_on_relationship_lag": name}))
        assert by["A"]["finish"] == "2026-03-05" and by["B"]["start"] == start, name


@pytest.mark.parametrize("kind,day", [("TT_FinMile", "2026-03-06"), ("TT_Mile", "2026-03-09")])
def test_a_milestone_has_one_day(kind, day):
    """After five days that end on Friday 6 March: the finish is reached that day, a start opens on Monday."""
    out, by = worked(xer({"A": {"days": 5}, "M": {"days": 0, "kind": kind}}, [("A", "M", "FS", 0)]))
    assert dates(by["M"]) == (day, day)
    names = {"TT_FinMile": "finish_milestone", "TT_Mile": "start_milestone"}
    given = {"activities": [{"id": "A", "duration": 5}, {"id": "M", "duration": 0, "type": names[kind], "predecessors": ["A"]}],
             "work_weekdays": [0, 1, 2, 3, 4], "project_start": "2026-03-02"}
    assert dates({a["id"]: a for a in answer("critical_path", given)["activities"]}["M"]) == (day, day)
    row = engine(**given)["result"]["results"][1]
    assert (row["early_start"], row["last_worked_day"]) == (day, day)


# ---------- constraints ----------
@pytest.mark.parametrize("held,held_at,b_dates,floats", [
    # A 5 days to 6 March, B 3 days after it, C 10 days beside them to 13 March
    ("", "", ("2026-03-09", "2026-03-11"), (2, 2)),
    ("CS_MSOA", "2026-03-10 08:00", ("2026-03-10", "2026-03-12"), (2, 1)),
    ("CS_MEOA", "2026-03-13 17:00", ("2026-03-11", "2026-03-13"), (2, 0)),
    ("CS_MSOB", "2026-03-10 08:00", ("2026-03-09", "2026-03-11"), (1, 1)),
    ("CS_MEOB", "2026-03-10 17:00", ("2026-03-09", "2026-03-11"), (-1, -1)),
    ("CS_MSO", "2026-03-10 08:00", ("2026-03-10", "2026-03-12"), (1, 0)),
    ("CS_MEO", "2026-03-17 17:00", ("2026-03-13", "2026-03-17"), (4, 0)),
    ("CS_ALAP", "", ("2026-03-11", "2026-03-13"), (2, 0)),
    ("CS_MANDSTART", "2026-03-05 08:00", ("2026-03-05", "2026-03-09"), (-2, 0)),
    ("CS_MANDFIN", "2026-03-16 17:00", ("2026-03-12", "2026-03-16"), (3, 0)),
])
def test_a_date_constraint_is_applied(held, held_at, b_dates, floats):
    tasks = {"A": {"days": 5}, "B": {"days": 3, "held": held, "held_at": held_at}, "C": {"days": 10}}
    out, by = worked(xer(tasks, [("A", "B", "FS", 0)]))
    assert dates(by["B"]) == b_dates and (by["A"]["total_float"], by["B"]["total_float"]) == floats
    assert out["critical_path"] == [i for i in sorted(by, key=lambda i: (by[i]["early_start_day"], by[i]["early_finish_day"], i))
                                    if by[i]["total_float"] <= 0]


def test_a_constraint_can_move_the_finish_and_a_must_finish_date_the_float():
    """A alone would end on 6 March. Held to end on Wednesday 18 it does, and B follows on the 19th and 20th."""
    tasks = {"A": {"days": 5, "held": "CS_MEO", "held_at": "2026-03-18 17:00"}, "B": {"days": 2}}
    out, _by = worked(xer(tasks, [("A", "B", "FS", 0)]))
    assert out["project_finish"] == "2026-03-20" and out["critical_path"] == ["A", "B"]
    out, by = worked(xer(tasks, [("A", "B", "FS", 0)], project={"plan_end_date": "2026-03-24 17:00"}))
    assert by["B"]["total_float"] == 2 and by["A"]["total_float"] == 0 and out["longest_path"] == ["A", "B"]
    loose = {"A": {"days": 5}, "B": {"days": 2}}
    out, by = worked(xer(loose, [("A", "B", "FS", 0)], project={"plan_end_date": "2026-03-24 17:00"}))
    assert out["critical_path"] == [] and out["longest_path"] == ["A", "B"] and "longest_path" in " ".join(out["notes"])


@pytest.mark.parametrize("project,options,expected", [
    ({"critical_path_type": "CT_TotFloat", "critical_drtn_hr_cnt": "16"}, {}, ["A", "C", "B"]),
    ({"critical_path_type": "CT_TotFloat", "critical_drtn_hr_cnt": "8"}, {}, ["C"]),
    ({"critical_path_type": "CT_DrivPath"}, {}, ["C"]),
    ({}, {"sched_open_critical_flag": "Y"}, ["A", "C", "B"]),
])
def test_critical_is_what_the_file_defines(project, options, expected):
    out, _by = worked(xer({"A": {"days": 5}, "B": {"days": 3}, "C": {"days": 10}}, [("A", "B", "FS", 0)], project=project, options=options))
    assert out["critical_path"] == expected


def test_a_p6_xml_gives_its_constraints_progress_and_options():
    """B1 started on time and has two days left at Monday 8 June: to the 9th. B3 must not start before Thursday 11."""
    added = lambda code, more: (f"<Id>{code}</Id>".encode(), f"<Id>{code}</Id>{more}".encode())
    content = depot_xml()
    for old, new in (added("B1", "<RemainingDuration>16</RemainingDuration>"), added(
            "B3", "<PrimaryConstraintType>Start On or After</PrimaryConstraintType><PrimaryConstraintDate>2026-06-11T08:00:00</PrimaryConstraintDate>"),
            (b'<ActualStartDate xsi:nil="true"/><Status>Not Started', b"<ActualStartDate>2026-06-01T08:00:00</ActualStartDate><Status>In Progress"),
            (b"<DataDate>2026-06-01T08", b"<DataDate>2026-06-08T08"),
            (b"<Id>DEPOT", b"<ScheduleOptions><OutOfSequenceScheduleType>Retained Logic</OutOfSequenceScheduleType></ScheduleOptions><Id>DEPOT")):
        assert old in content
        content = content.replace(old, new, 1)
    out, by = worked(content)
    assert dates(by["B1"]) == ("2026-06-01", "2026-06-09") and dates(by["B2"]) == ("2026-06-11", "2026-06-12")
    assert dates(by["B3"]) == ("2026-06-11", "2026-06-15") and out["project_finish"] == "2026-06-16"
    assert out["critical_path"] == ["B3", "B4"]


@pytest.mark.parametrize("task,options,named", [
    ({"held": "CS_NEW", "held_at": "2026-03-10 08:00"}, {}, "CS_NEW"), ({"held": "CS_MSO"}, {}, "has no date"),
    ({"begun": "2026-02-27 08:00", "left": 2}, {"sched_retained_logic": "N", "sched_progress_override": "N"}, "actual dates"),
    ({}, {"sched_float_type": "FT_ODD"}, "FT_ODD"),
])
def test_what_is_not_worked_out_is_named(task, options, named):
    out, _by = worked(xer({"A": {"days": 5, **task}}, options=options))
    assert any(named in n and "not worked out" in n for n in out["notes"]), out["notes"]


# ---------- against Primavera's own dates in the file ----------
def test_an_answer_that_is_not_primavera_s_says_so_first(tmp_path):
    """The dates in the file are of an earlier state: A was three days then."""
    stale = {"A": {"days": 5, "float": 0, "early_start": "2026-03-02 08:00", "early_finish": "2026-03-04 17:00"},
             "B": {"days": 2, "float": 0, "early_start": "2026-03-05 08:00", "early_finish": "2026-03-06 17:00"}}
    content = xer(stale, [("A", "B", "FS", 0)], project={"scd_end_date": "2026-03-06 17:00"})
    out, _by = worked(content)
    assert list(out)[2] == "disagreement" and out["agrees_with_primavera"] is False
    assert "2026-03-06 17:00" in out["disagreement"] and "2026-03-10 17:00" in out["disagreement"]
    assert out["primavera"]["finish"] == "2026-03-06 17:00" and out["project_finish"] == "2026-03-10"
    parsed = parse(tmp_path, content)
    assert list(parsed)[1] == "disagreement" and parsed["_note"] == parsed["disagreement"] and parsed["cpm"]["agrees_with_primavera"] is False
    book = answer("write_excel", {"content": content, "output_path": str(tmp_path / "plan.xlsx")})
    from openpyxl import load_workbook

    cells = [c for row in load_workbook(book["file"])["Schedule"].iter_rows(values_only=True) for c in row]
    assert out["disagreement"] in cells


def test_a_reason_the_file_gives_is_named_in_the_disagreement():
    tasks = {"A": {"days": 5, "float": 0, "early_start": "2026-03-02 08:00", "early_finish": "2026-03-12 17:00"}}
    content = xer(tasks, project={"scd_end_date": "2026-03-12 17:00"}, options={"sched_use_expect_end_flag": "Y"})
    head, rows = content.split("cstr_type", 1)[0], content.split("cstr_type", 1)[1]
    content = head + "expect_end_date\tcstr_type" + rows.replace("2026-03-12 17:00\t\t\t", "2026-03-12 17:00\t2026-03-12 17:00\t\t\t", 1)
    out, _by = worked(content)
    assert "the expected finish date on A" in out["disagreement"]


def test_an_answer_that_is_primavera_s_says_that_and_a_file_without_dates_that_nothing_was_checked():
    right = {"A": {"days": 5, "float": 0, "early_start": "2026-03-02 08:00", "early_finish": "2026-03-06 17:00"},
             "B": {"days": 2, "float": 3, "early_start": "2026-03-02 08:00", "early_finish": "2026-03-03 17:00"}}
    out, _by = worked(xer(right, project={"scd_end_date": "2026-03-06 17:00"}))
    assert out["agrees_with_primavera"] is True and "disagreement" not in out and out["primavera"]["same_total_float"] == 2
    # the finish agrees and one float does not: which activities are critical is another matter, and is said
    other, _by = worked(xer({**right, "B": {**right["B"], "float": 0}}, project={"scd_end_date": "2026-03-06 17:00"}))
    assert other["agrees_with_primavera"] is False and other["primavera"]["critical_in_one_only"] == ["B"]
    bare, _by = worked(xer({"A": {"days": 5}}))
    assert bare["agrees_with_primavera"] is None and "holds no finish" in bare["primavera"]["checked"]
    given, _by = worked(xer(right), work_weekdays=[0, 1, 2, 3, 4, 5])
    assert given["agrees_with_primavera"] is None and "you gave" in given["primavera"]["checked"]


# ---------- a list that was read is handed back ----------
def test_a_level_of_effort_drives_nothing_in_a_list_either():
    """Ten days of work and a supervisor of fifty: ten days."""
    content = xer({"W": {"days": 10}, "SUP": {"days": 50, "kind": "TT_LOE"}, "SUM": {"days": 60, "kind": "TT_WBS"}},
                  [("W", "SUP", "SS", 0)])
    read = answer("read", {"content": content})
    back = answer("critical_path", {"activities": read["activities"]})
    assert back["critical_path"] == ["W"] and back["project_duration"] == 10 and "SUP" in " ".join(back["notes"])
    parsed = engine(action="parse_xer", text=content)["result"]
    computed = engine(action="compute", activities=parsed["activities"])["result"]
    assert computed["critical_path"] == ["W"] and computed["project_duration"] == 10 and "SUP" in " ".join(computed["notes"])
    for kind in ("level_of_effort", "Level of Effort", "TT_LOE", "loe"):
        by_hand = [{"id": "x", "duration": 3}, {"id": "y", "duration": 40, "type": kind}, {"id": "z", "duration": 2, "predecessors": ["x", "y"]}]
        assert engine(activities=by_hand)["result"]["project_duration"] == 5 == answer("critical_path", {"activities": by_hand})["project_duration"]
    assert engine(activities=[{"id": "y", "duration": 4, "type": "loe"}])["status"] == "refused"


@pytest.mark.parametrize("content,reason", [
    (xer(UNDER_WAY, AFTER, "2026-03-23 08:00"), "work has started or finished on A, B, C"),
    (xer({"A": {"days": 5, "held": "CS_MEO", "held_at": "2026-03-18 17:00"}, "B": {"days": 2}}), "date constraints stand on A"),
    (xer({"A": {"days": 5}, "B": {"days": 6, "calendar": 2}}, calendars={1: clndr_data(FIVE), 2: clndr_data(SEVEN)}), "2 calendars"),
])
def test_a_list_that_cannot_hold_what_was_read_is_refused_not_answered_wrong(content, reason):
    activities = answer("read", {"content": content})["activities"]
    for action, more in (("critical_path", {}), ("manpower", {"work_weekdays": [0]}), ("write_excel", {"output_path": "x.xlsx"})):
        out = answer(action, {"activities": activities, **more})
        assert out["status"] == "refused" and reason in out["reason"] and "file_path or content" in out["reason"], out
    parsed = engine(action="parse_xer", text=content)["result"]
    assert "compute refuses it" in " ".join(parsed["notes"])
    refused = engine(action="compute", activities=parsed["activities"])
    assert refused["status"] == "refused" and reason in refused["error"]


BEGUN = [{"status": s} for s in ("In Progress", "in_progress", "IN-PROGRESS", "TK_Active", "complete", "Completed", "TK_Complete")] + [
    {"percent_complete": 60}, {"percent_complete": "0.5%"}, {"percent_complete": 100}, {"started": True}, {"finished": True},
    {"actual_start": "2026-03-02"}, {"actual_finish": "2026-03-04"}, {"remaining_duration": 4}, {"status": "not started", "percent_complete": 5}]
UNREAD = [({"status": s}, f"the status of A is {s!r}; it is one of not started, in progress, complete") for s in (
    "Active", "Started", "Finished", "Done", "60%", "on hold")] + [
    ({"percent_complete": p}, f"the percent complete of A is {p!r}") for p in ("half", -5, 160, True)] + [
    ({"started": "yes"}, "started on A is 'yes'"), ({"actual_start": "last week"}, "the actual start of A is 'last week'")]


def every_way(entry, tmp_path):
    """A of ten days with what is said of it, then B: by every action that works a list out, and through both blocks."""
    activities = [{"id": "A", "duration": 10, "resources": [{"trade": "steel", "count": 2}], **entry}, {"id": "B", "duration": 5, "predecessors": ["A"]}]
    week = {"work_weekdays": [0, 1, 2, 3, 4], "project_start": "2026-03-02"}
    yield answer("critical_path", {"activities": activities})
    yield answer("manpower", {"activities": activities, **week})
    yield answer("write_excel", {"activities": activities, "output_path": str(tmp_path / "a.xlsx")})
    for action, more in (("compute", {}), ("histogram", week), ("gantt", {}), ("compress", {"reductions": {"B": 1}}), ("write_excel", {"path": str(tmp_path / "b.xlsx")})):
        yield engine(action=action, activities=activities, **more)


@pytest.mark.parametrize("entry", BEGUN, ids=str)
def test_a_list_under_way_is_refused_however_it_is_said(entry, tmp_path):
    for out in every_way(entry, tmp_path):
        reason = out.get("reason") or out.get("error") or ""
        assert out["status"] == "refused" and "work has started or finished on A" in reason, out
        assert "file_path or content" in reason and "what remains" in reason and "project_start" in reason


@pytest.mark.parametrize("entry,reason", UNREAD, ids=str)
def test_a_word_that_says_how_far_work_is_is_read_from_a_stated_set_or_refused(entry, reason, tmp_path):
    for out in every_way(entry, tmp_path):
        assert out["status"] == "refused" and reason in (out.get("reason") or out.get("error")), out


@pytest.mark.parametrize("entry", [{"status": "Not Started"}, {"status": "not_started", "percent_complete": 0}, {"status": "TK_NotStart"},
                                   {"percent_complete": "0%", "started": False, "actual_start": None, "status": ""}], ids=str)
def test_a_list_not_begun_is_worked_out(entry, tmp_path):
    outs = list(every_way(entry, tmp_path))
    assert [out["status"] for out in outs] == ["ok"] * len(outs) and outs[0]["project_duration"] == 15 == outs[3]["result"]["project_duration"]


def test_the_look_ahead_over_a_list_leaves_out_what_is_finished_and_says_how_far_the_rest_is():
    dates = {"duration": 3, "start": "2026-03-02", "finish": "2026-03-04"}
    activities = [{"id": "a", **dates, "status": "Completed"}, {"id": "b", **dates, "percent_complete": 100}, {"id": "c", **dates, "percent_complete": 20},
                  {"id": "d", **dates}]
    out = answer("look_ahead", {"activities": activities, "as_of": "2026-03-02", "weeks": 1})
    assert {a["id"]: a["status"] for a in out["activities"]} == {"c": "in progress", "d": "not started"} and out["finished_left_out"] == 2


@pytest.mark.parametrize("key", ["start", "finish"])
def test_a_date_on_a_list_is_refused_by_name_where_it_would_not_be_kept(key, tmp_path):
    for out in every_way({key: "2026-04-01"}, tmp_path):
        assert out["status"] == "refused" and f"{key} is given on A" in (out.get("reason") or out.get("error")), out
    # an answer handed back holds the dates that were worked out: they are worked out anew, and that is said
    week = {"work_weekdays": [0, 1, 2, 3, 4], "project_start": "2026-03-02"}
    placed = answer("critical_path", {"activities": [{"id": "A", "duration": 3}, {"id": "B", "duration": 2, "predecessors": ["A"]}], **week})["activities"]
    again = answer("critical_path", {"activities": [{**a, "predecessors": ["A"] if a["id"] == "B" else []} for a in placed], **week, "project_start": "2026-03-03"})
    assert again["project_finish"] == "2026-03-09" and "worked out anew" in " ".join(again["notes"])


@pytest.mark.parametrize("days,week,finish", [(5, [0, 1, 2, 3, 4], "2026-03-06"), (6, [0, 1, 2, 3, 4], "2026-03-09"), (4, [6, 0, 1, 2, 3], "2026-03-05"),
                                              (5, [6, 0, 1, 2, 3], "2026-03-08"), (1, [0], "2026-03-02")])
def test_both_blocks_give_one_finish_the_last_day_worked(days, week, finish):
    given = {"activities": [{"id": "A", "duration": days}, {"id": "M", "duration": 0, "type": "finish_milestone", "predecessors": ["A"]}],
             "work_weekdays": week, "project_start": "2026-03-02"}
    ours, theirs = answer("critical_path", given), engine(**given)["result"]
    assert ours["project_finish"] == finish == theirs["project_finish"]
    for row in theirs["results"]:
        assert row["early_finish"] == row["last_worked_day"] == row["late_finish"] == finish
    if week == [0, 1, 2, 3, 4]:  # and the same work out of a file
        text = xer({"A": {"days": days}})
        assert engine(text=text)["result"]["project_finish"] == finish == worked(text)[0]["project_finish"]


@pytest.mark.parametrize("entry,named", [
    ({"id": "b", "duration": 3, "predecesors": ["a"]}, "'predecessors'"), ({"id": "b", "duratoin": 3}, "'duration'"),
    ({"id": "b", "duration": 3, "predecessors": [{"id": "a", "typ": "SS"}]}, "'type'"),
    ({"id": "b", "duration": 3, "predecessors": [{"id": "a", "lagg": 2}]}, "'lag'"),
    ({"id": "b", "duration": 3, "resources": [{"trade": "steel", "cuont": 3}]}, "'count'"),
])
def test_a_misspelt_field_is_named_never_dropped(entry, named):
    activities = [{"id": "a", "duration": 2}, entry]
    for reason in (answer("critical_path", {"activities": activities})["reason"], engine(activities=activities)["error"]):
        assert f"did you mean {named}" in reason
    row = {"id": "R", "name": "Row", "duration_days": {"value": 2, "basis": {"label": "planner"}}}
    built = answer("build", {"rows": [row, {**row, "id": "S", "predecesors": ["R"]}, {**row, "id": "T", "predecessors": [{"id": "R", "lags": 2}]}]})
    assert set(built["refused"]) == {"S", "T"} and "did you mean" in built["refused"]["S"][0]


def test_a_trade_without_a_count_is_refused_not_one_person():
    for resources in ([{"trade": "steel"}], [{"trade": "steel", "count": 2}, {"trade": "form", "count": None}]):
        out = engine(action="histogram", activities=[{"id": "a", "duration": 2, "resources": resources}], work_weekdays=[0, 1, 2, 3, 4])
        assert out["status"] == "refused" and "count" in out["error"], out


def test_the_parser_never_puts_the_planned_start_for_the_data_date(tmp_path):
    out = parse(tmp_path, xer({"A": {"days": 5}}, data_date="", project={"plan_start_date": "2026-03-02 08:00"}))
    project = out["schedule_data"]["project"]
    assert project["data_date"] is None and project["planned_start"] == "2026-03-02" and "holds no data date" in " ".join(out["notes"])
    assert parse(tmp_path, xer({"A": {"days": 5}}))["schedule_data"]["project"]["data_date"] == "2026-03-02"


# ---------- what an activity can slip ----------
def floats(out):
    return {a["id"]: a["total_float"] for a in out["activities"]}


@pytest.mark.parametrize("tasks,links,floats_by_hand,path,finish", [
    # A of 10 days ends the project; B of 2 is tied to its start and may slip eight
    ({"A": 10, "B": 2}, [("A", "B", "SS", 0)], {"A": 0, "B": 8}, ["A"], 10),
    # S, then A; B of 4 starts a day after A: it ends on day 7 of 12
    ({"S": 2, "A": 10, "B": 4}, [("S", "A", "FS", 0), ("A", "B", "SS", 1)], {"S": 0, "A": 0, "B": 5}, ["S", "A"], 12),
    # two follow A, both by its start, and one of them ends it all with A
    ({"A": 6, "B": 1, "C": 4}, [("A", "B", "SS", 0), ("A", "C", "SS", 2)], {"A": 0, "B": 5, "C": 0}, ["A", "C"], 6),
    # B may end as soon as A has started
    ({"A": 9, "B": 3}, [("A", "B", "SF", 1)], {"A": 0, "B": 6}, ["A"], 9),
    # B starts four days before A ends, and is short: A still ends it
    ({"A": 9, "B": 2}, [("A", "B", "FS", -4)], {"A": 0, "B": 2}, ["A"], 9),
    ({"A": 5, "B": 5}, [("A", "B", "FF", -3)], {"A": 0, "B": 0}, ["A", "B"], 5),
])
def test_what_ends_the_project_is_critical_whatever_follows_its_start(tmp_path, tasks, links, floats_by_hand, path, finish):
    content = xer({i: {"days": d} for i, d in tasks.items()}, links)
    given = [{"id": i, "duration": d, "predecessors": [{"id": b, "type": k, "lag": n} for b, a, k, n in links if a == i]} for i, d in tasks.items()]
    out, _by = worked(content)
    listed = answer("critical_path", {"activities": given})
    for found in (out, listed):
        assert floats(found) == floats_by_hand and found["critical_path"] == path and found["project_duration"] == finish
        assert all(a["late_finish_day"] <= finish for a in found["activities"])
    assert parse(tmp_path, content)["critical_path"] == path
    results = engine(activities=given)["result"]
    assert results["critical_path"] == path and {r["id"]: r["total_float"] for r in results["results"]} == floats_by_hand
    # a day off what is critical and ends the project is a day gained, or another activity ends it
    cut = engine(action="compress", activities=given, reductions={path[-1]: 1})["result"]
    assert cut["critical_path"] and cut["project_duration"] <= finish


def test_a_must_finish_date_is_the_end_float_counts_to():
    """A ends on Friday 13 March, B is tied to its start. To Wednesday 18 there are three days; to Wednesday 11, two are missing."""
    tasks, links = {"A": {"days": 10}, "B": {"days": 2}}, [("A", "B", "SS", 0)]
    for must, expected in (("2026-03-18 17:00", {"A": 3, "B": 11}), ("2026-03-11 17:00", {"A": -2, "B": 6})):
        out, by = worked(xer(tasks, links, project={"plan_end_date": must}))
        assert floats(out) == expected and max(a["late_finish"] for a in by.values()) == must[:10]


SUN_TO_THU = {d: EIGHT for d in (1, 2, 3, 4, 5)}


@pytest.mark.parametrize("week,days,kind,spare", [
    # A ends on Saturday 7 March and may end on Sunday 8: B starts on Monday whatever stands between them
    (SEVEN, 6, "TT_FinMile", 1), (SEVEN, 6, "TT_Mile", 1), (SEVEN, 6, None, 1), (SEVEN, 5, "TT_FinMile", 2), (SEVEN, 5, "TT_Mile", 2),
    (SIX, 5, "TT_FinMile", 1), (SEVEN, 7, "TT_FinMile", 0),
    # Sunday to Thursday, five days from Monday 2 March end on Sunday 8: the next day it works is Monday, when B starts
    (SUN_TO_THU, 5, "TT_FinMile", 0), (SUN_TO_THU, 5, "TT_Mile", 0),
])
def test_a_milestone_on_another_calendar_takes_no_float(week, days, kind, spare):
    calendars = {1: clndr_data(FIVE), 2: clndr_data(week)}
    tasks = {"A": {"days": days, "calendar": 2}, **({"M": {"days": 0, "kind": kind}} if kind else {}), "B": {"days": 5}}
    chain = list(tasks)
    out, by = worked(xer(tasks, [(a, b, "FS", 0) for a, b in zip(chain, chain[1:])], calendars=calendars))
    assert floats(out) == {"A": spare, "B": 0, **({"M": 0} if kind else {})} and by["B"]["start"] == "2026-03-09"
    assert by["A"]["late_start"] >= "2026-03-02"
    if kind:  # it cannot slip, so its late date is its early date, on the same side of the week-end
        assert (by["M"]["late_start"], by["M"]["late_finish"]) == dates(by["M"])


def test_two_milestones_and_three_calendars_and_a_lag_back_leave_nothing_late():
    """A ends on Saturday 7 March, the first milestone is Monday to Friday, the second Sunday to Thursday, and B starts
    two days before it: nothing is held to a date, so nothing is short of time."""
    calendars = {1: clndr_data(FIVE), 2: clndr_data(SEVEN), 3: clndr_data(SUN_TO_THU)}
    for first, second in (("TT_FinMile", "TT_FinMile"), ("TT_Mile", "TT_FinMile"), ("TT_FinMile", "TT_Mile")):
        for lag in (-2, -1, 0, 1):
            tasks = {"A": {"days": 6, "calendar": 2}, "M": {"days": 0, "kind": first}, "N": {"days": 0, "kind": second, "calendar": 3}, "B": {"days": 9}}
            out, _by = worked(xer(tasks, [("A", "M", "FS", 0), ("M", "N", "FS", 0), ("N", "B", "FS", lag)], calendars=calendars))
            assert min(floats(out).values()) == 0 and "B" in out["critical_path"], (first, second, lag)


def test_work_ends_with_its_shift_as_primavera_has_it():
    """B works Monday to Friday and must not end before A does, around the clock. A ends with it on Friday 6 March at
    17:00. B would still hand on to C on Monday if A ended in the week-end, but B's own last day is Friday."""
    calendars = {1: clndr_data(FIVE), 2: clndr_data({d: [("00:00", "00:00")] for d in range(1, 8)})}
    round_the_clock = {"days": 105 / 8, "calendar": 2}
    out, _by = worked(xer({"A": round_the_clock, "B": {"days": 5}, "C": {"days": 1}}, [("A", "B", "FF", 0), ("B", "C", "FS", 0)], calendars=calendars))
    assert floats(out) == {"A": 0, "B": 0, "C": 0}


# ---------- a second calculation ----------
@pytest.mark.parametrize("under_way", [False, True])
def test_random_programmes_come_out_as_slipping_each_activity_shows(under_way):
    """``primavera_search`` slips every activity by half hours and works the whole programme out again each time."""
    for seed in range(250):
        rng = random.Random(f"{seed} {under_way}")
        calendars, items, now, options = search.network(rng, under_way)
        placed, end = search.solve(items, now, options)
        content = search.as_xer(calendars, items, now, options, placed, end)
        out, _by = worked(content)
        assert out["project_finish_at"] == search.at(end).isoformat(timespec="minutes"), seed
        assert out["critical_path"] or options["must"] is not None or not placed, seed
        programme = open_schedule(content)
        ours = critical.work_out(programme, programme.project["data_date"], None, programme.week({})[0]).done.placed
        # what is put as late as possible stands on the last minute that will do; the search goes by half hours
        near = timedelta(minutes=59 if any(a["held"][0] == "CS_ALAP" for a in items) else 0)
        for i, expected in placed.items():
            p = ours[f"T{i}"]
            found = (*(moment(x) for x in (p.early_start, p.early_finish, p.late_start, p.late_finish)),
                     *(timedelta(minutes=int(x)) for x in (p.total_float, p.free_float)))
            by_hand = (*(search.at(x) for x in expected[:4]), *(timedelta(hours=x) for x in expected[4:]))
            assert all(abs(a - b) <= near for a, b in zip(found, by_hand)), (seed, i, found, by_hand)
        if not near:
            assert out["agrees_with_primavera"] is not False, seed


def test_dates_of_an_update_move_with_the_data_date():
    """The same work a week later in the same state ends a week later, whatever the week starts on."""
    for shift in (7, 14):
        later = (date(2026, 3, 23) + timedelta(days=shift)).isoformat()
        out, _by = worked(xer(UNDER_WAY, AFTER, f"{later} 08:00"))
        assert out["project_finish"] == (date(2026, 4, 15) + timedelta(days=shift)).isoformat()
