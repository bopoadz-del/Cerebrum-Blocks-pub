"""The primavera block as a product uses it: its folder copied to an empty place, away from the Store.

The figures are worked out by hand; ``primavera_files`` says how.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

from tests.blocks.primavera_files import (
    clndr_data,
    depot_xml,
    table,
    two_projects_xer,
    yard_xer,
)

ROOT = Path(__file__).resolve().parents[2]
WEEK = [0, 1, 2, 3, 4]
#: dig 5 days, pour 3, cure alongside from the third day of dig, hand over; 8 days, 2 of float on cure
CHAIN = [
    {"id": "dig", "duration": 5, "manpower": 5, "cost": "100.00"},
    {"id": "pour", "duration": 3, "predecessors": ["dig"], "manpower": 6, "cost": "50.01"},
    {"id": "cure", "duration": 4, "predecessors": [{"id": "dig", "type": "SS", "lag": 2}]},
    {"id": "hand over", "duration": 0, "predecessors": ["pour", "cure"]},
]


@pytest.fixture(scope="module")
def block(tmp_path_factory):
    """The block as a product gets it: a copy of its folder, away from the Store."""
    here = tmp_path_factory.mktemp("product") / "vendor" / "primavera"
    shutil.copytree(ROOT / "block_registry" / "primavera", here, ignore=shutil.ignore_patterns("__pycache__"))
    spec = importlib.util.spec_from_file_location("primavera_block", here / "block.py")
    module = importlib.util.module_from_spec(spec)
    # Another test may have loaded the Store's own copy first: set it aside, and put it back.
    aside = {name: sys.modules.pop(name) for name in list(sys.modules) if name.split(".")[0] == "kprimavera"}
    path = list(sys.path)
    spec.loader.exec_module(module)
    import kprimavera

    assert Path(kprimavera.__file__).is_relative_to(here), "the code that runs is the block's own"
    yield module
    for name in [name for name in sys.modules if name.split(".")[0] == "kprimavera"]:
        del sys.modules[name]
    sys.modules.update(aside)
    sys.path[:] = path


@pytest.fixture(scope="module")
def primavera(block):
    return block.Primavera()


def _ok(answer):
    assert answer["status"] == "ok", answer
    return answer


def _by_id(answer):
    return {a["id"]: a for a in answer["activities"]}


def test_the_folder_needs_nothing_of_the_store(tmp_path):
    """In a new process, from an empty folder, with the Store not on the path."""
    shutil.copytree(ROOT / "block_registry" / "primavera", tmp_path / "p", ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "plan.xer").write_text(yard_xer(), encoding="cp1252", newline="")
    code = ("import sys, json; sys.path = [p for p in sys.path if p]; sys.path.insert(0, 'p'); from block import Primavera; "
            "print(json.dumps(Primavera().critical_path(file_path='plan.xer'))); "
            "assert not [m for m in sys.modules if m.split('.')[0] in ('app', 'block_registry')]")
    done = subprocess.run([sys.executable, "-I", "-B", "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["project_duration"] == 8.5
    for source in (ROOT / "block_registry" / "primavera").rglob("*.py"):
        assert "import app" not in source.read_text(encoding="utf-8") and "from app" not in source.read_text(encoding="utf-8")


# ---------- reading ----------
def test_a_xer_is_read_with_its_own_days_week_and_links(primavera, tmp_path):
    path = tmp_path / "plan.xer"
    path.write_text(yard_xer().replace("Set out", "Tracé"), encoding="cp1252", newline="")
    out = _ok(primavera.read(file_path=str(path)))
    acts = _by_id(out)
    assert acts["A1000"]["name"] == "Tracé"
    assert {i: a["duration"] for i, a in acts.items()} == {"A1000": 2, "A1010": 5, "A1020": 0.5, "A1030": 3, "M9000": 0, "L0001": 8.5}
    assert acts["A1020"]["predecessors"] == [{"id": "A1010", "type": "FS", "lag": 1, "lag_hours": 10}]
    assert acts["A1030"]["predecessors"][0]["type"] == "SS"
    calendar = out["calendars"][0]
    assert calendar["work_weekdays"] == [0, 1, 2, 3, 6] and calendar["hours_per_day"] == 10
    assert calendar["holidays"] == ["2026-03-10"] and calendar["worked_dates"] == ["2026-03-13"]
    assert out["project"]["data_date"] == "2026-03-01"


@pytest.mark.parametrize("namespace", ["http://xmlns.oracle.com/Primavera/P6/V8.3/API/BusinessObjects", "urn:any-later-version"])
def test_a_p6_xml_is_read_whatever_its_namespace(primavera, namespace):
    out = _ok(primavera.read(content=depot_xml(namespace)))
    acts = _by_id(out)
    assert {i: a["duration"] for i, a in acts.items()} == {"B1": 5, "B2": 2, "B3": 3, "B4": 1}
    assert [(a["predecessors"][0]["type"], a["predecessors"][0]["lag"]) for i, a in sorted(acts.items()) if i != "B1"] == [
        ("FS", 1), ("SS", 2), ("FF", 1)]
    assert out["calendars"][0]["work_weekdays"] == WEEK and out["calendars"][0]["holidays"] == ["2026-06-04"]
    assert _ok(primavera.read(content=depot_xml(namespace).decode()))["activity_count"] == 4  # the same as text


@pytest.mark.parametrize("given,reason", [
    ({}, "give one of"), ({"content": "   "}, "empty"), ({"content": 12345}, "12345"), ({"content": ""}, "empty"),
    ({"content": "a letter, not a schedule"}, "no %T table"), ({"content": "%T\tPROJECT\n%F\tproj_id\n%R\t1\n%E"}, "TASK"),
    ({"content": "<Project><Tasks><Task/></Tasks></Project>"}, "no Primavera activities"),
    ({"content": "<APIBusinessObjects><Project></APIBusinessObjects>"}, "cannot be read"),
    ({"content": '<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'}, "document type"),
    ({"file_path": "no/such/file.xer"}, "there is no file"), ({"file_path": 7}, "file_path is 7"),
    ({"content": yard_xer(), "file_path": "x"}, "only one"), ({"content": yard_xer(), "fil": 1}, "does not take fil"),
    ({"content": yard_xer(), "hours_per_day": 25}, "hours_per_day is 25"),
])
def test_what_is_not_a_schedule_is_refused_with_the_reason(primavera, given, reason):
    out = primavera.read(**given)
    assert out["status"] == "refused" and reason in out["reason"], out


def test_a_damaged_file_is_refused_not_read_as_zero(primavera):
    broken = [("PR_SS\t10", "PR_XX\t10", "PR_XX"), ("\t50\t50\t0\t", "\tfifty\t50\t0\t", "fifty"), ("\tA1010\t", "\tA1000\t", "more than one activity"),
              ("PR_FS\t10", "PR_FS\tten", "the lag from A1010 to A1020"), ("\t50\t50\t0\t", "\t-50\t50\t0\t", "less than zero")]
    for old, new, reason in broken:
        assert old in yard_xer()
        out = primavera.critical_path(content=yard_xer().replace(old, new, 1))
        assert out["status"] == "refused" and reason in out["reason"], out


def test_a_file_with_several_projects_asks_which(primavera):
    asked = primavera.critical_path(content=two_projects_xer())
    assert asked["status"] == "refused" and "NORTH" in asked["reason"] and "SOUTH" in asked["reason"]
    assert _ok(primavera.critical_path(content=two_projects_xer(), project="NORTH"))["project_duration"] == 5
    south = _ok(primavera.critical_path(content=two_projects_xer(), project=2))
    assert south["project_duration"] == 3 and "outside this project" in " ".join(south["notes"])
    assert primavera.read(content=two_projects_xer(), project="EAST")["status"] == "refused"


def test_hours_without_a_calendar_are_not_turned_into_days(primavera):
    bare = "\n".join([*table("TASK", ["task_id", "task_code", "target_drtn_hr_cnt"], [[1, "X", 36], [2, "Y", 9]]), "%E"])
    assert _by_id(_ok(primavera.read(content=bare)))["X"]["duration"] is None
    refused = primavera.critical_path(content=bare)
    assert refused["status"] == "refused" and "hours_per_day" in refused["reason"]
    assert _ok(primavera.critical_path(content=bare, hours_per_day=9))["project_duration"] == 4
    assert _ok(primavera.critical_path(content=bare, hours_per_day=12))["project_duration"] == 3


def test_a_date_that_is_none_is_named_and_left_empty(primavera):
    xer = _ok(primavera.read(content=yard_xer().replace("2026-03-03 07:00", "early March", 1)))
    assert _by_id(xer)["A1010"]["start"] is None and "early March" in " ".join(xer["notes"])
    xml = _ok(primavera.read(content=depot_xml().replace(b"<StartDate>2026-06-10T08:00:00", b"<StartDate>soon", 1)))
    assert _by_id(xml)["B2"]["start"] is None and "soon" in " ".join(xml["notes"])


def test_the_lag_is_counted_on_the_calendar_the_file_names(primavera):
    """Ten hours of lag after an activity of ten-hour days are a day; on the later activity's five-hour days, two."""
    lines = yard_xer().split("\r\n")
    calendar = next(i for i, line in enumerate(lines) if line.startswith("%R\t1\tSite"))
    lines.insert(calendar + 1, "%R\t2\tHalf\t5\t")
    text = "\r\n".join(lines).replace("%R\t3\t7\t70\t1\tA1020", "%R\t3\t7\t70\t2\tA1020")
    option = lambda name: text.replace("%T\tTASKRSRC", "\r\n".join(
        table("SCHEDOPTIONS", ["proj_id", "sched_calendar_on_relationship_lag"], [[7, name]])) + "\r\n%T\tTASKRSRC")
    lag = lambda content: _by_id(_ok(primavera.read(content=content)))["A1020"]["predecessors"][0]["lag"]
    assert [lag(text), lag(option("rcal_Predecessor")), lag(option("rcal_Successor"))] == [1, 1, 2]
    elapsed = _ok(primavera.read(content=option("rcal_24Hour")))
    assert _by_id(elapsed)["A1020"]["predecessors"][0]["lag"] == round(10 / 24, 4) and "elapsed" in " ".join(elapsed["notes"])


@pytest.mark.parametrize("stated,shifts,days", [
    ("", [("08:00", "12:00"), ("13:00", "16:30")], 4), ("", [("20:00", "08:00")], 2.5), ("10", [("08:00", "16:00")], 3),
])
def test_a_calendar_that_states_no_hours_counts_its_shift(primavera, stated, shifts, days):
    """30 hours on a shift of seven and a half hours, on a night shift of twelve, and by the ten a calendar states."""
    text = "\n".join([*table("CALENDAR", ["clndr_id", "clndr_name", "day_hr_cnt", "clndr_data"],
                             [[1, "Site", stated, clndr_data({d: shifts for d in range(2, 7)})]]),
                      *table("TASK", ["task_id", "task_code", "clndr_id", "target_drtn_hr_cnt"], [[1, "A", 1, 30]]), "%E"])
    out = _ok(primavera.read(content=text))
    assert _by_id(out)["A"]["duration"] == days and out["calendars"][0]["work_weekdays"] == WEEK
    assert bool(out["notes"]) is (stated == "10"), "a day of ten hours on a shift of eight is said"


# ---------- the critical path ----------
def test_the_critical_path_of_a_xer(primavera):
    out = _ok(primavera.critical_path(content=yard_xer(), near_critical_band_days=3))
    assert out["project_duration"] == 8.5 and out["critical_path"] == ["A1000", "A1010", "A1020", "M9000"]
    survey = _by_id(out)["A1030"]
    assert (survey["early_start_day"], survey["late_start_day"], survey["total_float"], survey["free_float"]) == (3, 5.5, 2.5, 2.5)
    assert out["near_critical"] == ["A1030"]
    # the holiday is skipped: day 8 of the network is 12 March
    assert (_by_id(out)["A1010"]["finish"], _by_id(out)["A1020"]["start"], out["project_finish"]) == ("2026-03-09", "2026-03-12", "2026-03-12")
    assert "'Site' in the file" in out["working_week"]["from"] and "L0001" in " ".join(out["notes"])


def test_the_critical_path_of_a_p6_xml(primavera):
    out = _ok(primavera.critical_path(content=depot_xml(), near_critical_band_days=2))
    assert out["project_duration"] == 8 and out["critical_path"] == ["B1", "B2"]
    assert (_by_id(out)["B3"]["total_float"], _by_id(out)["B3"]["free_float"], _by_id(out)["B4"]["total_float"]) == (2, 0, 2)
    assert out["near_critical"] == ["B3", "B4"] and out["project_finish"] == "2026-06-11"


def test_week_and_band_are_never_assumed(primavera):
    out = _ok(primavera.critical_path(activities=CHAIN))
    assert out["near_critical"] is None and out["project_finish"] is None
    assert set(out["not_given"]) == {"work_weekdays", "project_start", "near_critical_band_days"}
    refused = primavera.critical_path(activities=CHAIN, project_start="2026-01-05")
    assert refused["status"] == "refused" and "work_weekdays" in refused["reason"]
    # 8 days from Monday 5 January: Wednesday 14 on five days a week, Tuesday 13 on six; the 7th off adds one
    ends = [_ok(primavera.critical_path(activities=CHAIN, project_start="2026-01-05", work_weekdays=w, holidays=h))["project_finish"]
            for w, h in ((WEEK, []), ([*WEEK, 5], []), (WEEK, ["2026-01-07"]))]
    assert ends == ["2026-01-14", "2026-01-13", "2026-01-15"]


@pytest.mark.parametrize("given,reason", [
    ({"activities": []}, "empty"), ({"activities": "dig"}, "empty"), ({"activities": [5]}, "activity 1 is 5"),
    ({"activities": [{"duration": 1}]}, "no id"), ({"activities": [{"id": "a", "duration": -1}]}, "duration of a"),
    ({"activities": [{"id": "a", "duration": "soon"}]}, "soon"), ({"activities": [{"id": "a"}]}, "no duration"),
    ({"activities": [{"id": "a", "duration": 1}, {"id": "a", "duration": 2}]}, "more than one"),
    ({"activities": [{"id": "a", "duration": 1, "predecessors": ["ghost"]}]}, "ghost"),
    ({"activities": [{"id": "a", "duration": 1, "predecessors": ["b"]}, {"id": "b", "duration": 1, "predecessors": ["a"]}]}, "a, b"),
    ({"activities": [{"id": "a", "duration": 1, "predecessors": [{"id": "a", "type": "XX"}]}]}, "XX"),
    ({"activities": CHAIN, "near_critical_band_days": 0}, "positive"), ({"activities": CHAIN, "near_critical_band_days": "wide"}, "wide"),
    ({"activities": CHAIN, "work_weekdays": [7]}, "Sunday=6"), ({"activities": CHAIN, "work_weekdays": []}, "work_weekdays"),
    ({"activities": CHAIN, "holidays": ["2026-01-01"]}, "worked weekdays"),
    ({"activities": CHAIN, "work_weekdays": WEEK, "holidays": ["01/02/2026"]}, "a holiday"),
    ({"activities": CHAIN, "work_weekdays": WEEK, "project_start": "tomorrow"}, "project_start"),
])
def test_a_network_that_cannot_be_right_is_refused(primavera, given, reason):
    out = primavera.critical_path(**given)
    assert out["status"] == "refused" and reason in out["reason"], out


# ---------- what comes, who is there, what moved ----------
def test_the_look_ahead_starts_at_the_data_date(primavera):
    week = _ok(primavera.look_ahead(content=yard_xer(data_date="2026-03-08 07:00"), weeks=1))
    assert (week["as_of"], week["window_end"]) == ("2026-03-08", "2026-03-14")
    assert [a["id"] for a in week["activities"]] == ["L0001", "A1010", "A1030", "A1020", "M9000"]
    three_days = _ok(primavera.look_ahead(content=depot_xml(), days=3))
    assert [a["id"] for a in three_days["activities"]] == ["B1", "B3"]
    later = _ok(primavera.look_ahead(content=depot_xml(), days=2, as_of="2026-06-09"))
    assert [a["id"] for a in later["activities"]] == ["B4", "B2"]


@pytest.mark.parametrize("given,reason", [
    ({"content": yard_xer()}, "how far"), ({"content": yard_xer(), "weeks": 1, "days": 1}, "how far"),
    ({"content": yard_xer(), "weeks": 0}, "one or more"), ({"content": yard_xer(), "weeks": "two"}, "two"),
    ({"content": yard_xer(), "weeks": 1, "as_of": "soon"}, "soon"),
    ({"content": yard_xer().replace("last_recalc_date", "other"), "weeks": 1}, "no data date"),
    ({"activities": CHAIN, "weeks": 1}, "as_of"), ({"activities": [], "weeks": 1, "as_of": "2026-01-01"}, "empty"),
])
def test_a_look_ahead_without_a_window_is_refused(primavera, given, reason):
    out = primavera.look_ahead(**given)
    assert out["status"] == "refused" and reason in out["reason"], out


def test_the_peak_is_the_busiest_day_not_the_busiest_week(primavera):
    crews = [{"id": "a", "duration": 2, "manpower": 5}, {"id": "b", "duration": 2, "predecessors": ["a"], "manpower": 6},
             {"id": "c", "duration": 8}]
    out = _ok(primavera.manpower(activities=crews, work_weekdays=WEEK, hours_per_day=9))
    assert out["people_on_busiest_day"] == 6 and out["busiest_day"] == 3
    assert (out["total_man_days"], out["total_man_hours"]) == (22, 198)
    file = _ok(primavera.manpower(content=yard_xer()))  # 250 h over 5 days and 90 over 3, ten hours a day: 5 and 3 people
    assert file["people_on_busiest_day"] == 8 and file["busiest_date"] == "2026-03-04"
    assert [(p["man_hours"], p["man_days"]) for p in file["periods"]] == [(210, 21), (130, 13)]
    assert "Stone" not in file["by_trade"]["totals"]


def test_months_follow_the_calendar(primavera):
    out = _ok(primavera.manpower(activities=[{"id": "a", "duration": 25, "manpower": 2}], work_weekdays=WEEK,
                                 project_start="2026-01-19", period="month"))
    assert [p["man_days"] for p in out["periods"]] == [20, 30]  # ten working days left in January, fifteen in February


@pytest.mark.parametrize("given,reason", [
    ({"activities": CHAIN}, "working week"), ({"activities": [{"id": "a", "duration": 1}], "work_weekdays": WEEK}, "people"),
    ({"activities": CHAIN, "work_weekdays": WEEK, "period": "year"}, "year"),
    ({"activities": CHAIN, "work_weekdays": WEEK, "period": "month"}, "project start"),
    ({"content": depot_xml().replace(b"Labor<", b"Material<")}, "no labour hours"),
])
def test_manpower_that_cannot_be_known_is_refused(primavera, given, reason):
    out = primavera.manpower(**given)
    assert out["status"] == "refused" and reason in out["reason"], out


def test_an_update_is_set_against_its_baseline(primavera, tmp_path):
    base = tmp_path / "base.xer"
    base.write_text(yard_xer(), encoding="utf-8")
    later = yard_xer(70).replace("2026-03-12 18:00", "2026-03-16 18:00").replace("2026-03-09 18:00", "2026-03-11 18:00").replace("PR_SS\t10", "PR_SS\t20")
    out = _ok(primavera.compare(baseline=str(base), update={"content": later}))
    moved = {m["id"]: m for m in out["changed"]}
    assert out["project_finish_moved_days"] == 4 and moved["A1010"]["finish_moved_days"] == 2
    assert moved["A1010"]["duration_changed_days"] == 2
    assert moved["A1030"]["links_added"] == ["A1010 SS+2"] and moved["A1030"]["links_removed"] == ["A1010 SS+1"]
    assert "A1000" not in moved and out["compared"] == 6
    back = _ok(primavera.compare(baseline={"content": later}, update={"content": yard_xer()}))
    assert back["project_finish_moved_days"] == -4 and back["later"] == []
    lists = _ok(primavera.compare(
        baseline={"activities": [{"id": "a", "duration": 3, "start": "2026-01-01", "finish": "2026-01-03"}, {"id": "gone", "duration": 1}]},
        update={"activities": [{"id": "a", "duration": 3, "start": "2026-01-02", "finish": "2026-01-05"}, {"id": "new", "duration": 1}]}))
    assert (lists["later"], lists["added"][0]["id"], lists["removed"][0]["id"]) == (["a"], "new", "gone")


@pytest.mark.parametrize("given,reason", [
    ({}, "baseline is not given"), ({"baseline": {"content": yard_xer()}}, "update is not given"),
    ({"baseline": {"content": yard_xer()}, "update": {"content": depot_xml()}}, "share no activity"),
    ({"baseline": "  ", "update": {"content": yard_xer()}}, "baseline: file_path"),
    ({"baseline": {"activities": []}, "update": {"content": yard_xer()}}, "baseline: activities is empty"),
    ({"baseline": {"activities": [{"id": "a"}]}, "update": {"activities": [{"id": "a"}]}}, "no dates and no durations"),
])
def test_two_things_that_are_not_one_schedule_are_not_compared(primavera, given, reason):
    out = primavera.compare(**given)
    assert out["status"] == "refused" and reason in out["reason"], out


# ---------- built from rows ----------
def _fig(value, label="planner", **more):
    return {"value": value, "basis": {"label": label}, **more}


ROWS = [
    {"id": "R1", "name": "Trench", "quantity": _fig(1000), "norm": _fig(0.4, unit="mh_per_unit"), "crew": _fig(5), "shift_hours": _fig(10)},
    {"id": "R2", "name": "Pipe", "quantity": _fig(90), "norm": _fig(12, unit="output_per_crew_day", heads=4), "crew": _fig(8),
     "shift_hours": _fig(8), "predecessors": [{"id": "R1", "type": "SS", "lag_days": 3}]},
    {"id": "R3", "name": "Test", "duration_days": {"value": 1.5, "basis": {"assumed": True, "reason": "no record"}},
     "predecessors": ["R2"]},
]


def test_a_schedule_is_built_from_rows_and_carried_on(primavera, tmp_path):
    """Built, dated, manned, written, changed and changed back: the figures come back to what they were."""
    out = _ok(primavera.build(rows=ROWS, work_weekdays=WEEK, project_start="2026-02-02"))
    acts = _by_id(out)
    # 400 man-hours / 50 a day = 8 days; 90/12 crew-days of 4 people at 8 h = 240 man-hours / 64 = 3.75, so 4 days
    assert (acts["R1"]["man_hours"], acts["R1"]["duration"], acts["R2"]["man_hours"], acts["R2"]["duration"]) == (400, 8, 240, 4)
    assert (acts["R2"]["early_start_day"], acts["R3"]["early_finish_day"], out["project_duration"]) == (3, 8.5, 8.5)
    assert out["total_man_hours"] == 640 and out["assumed_figures"] == [{"row": "R3", "figure": "duration_days", "reason": "no record"}]
    people = _ok(primavera.manpower(activities=out["activities"], work_weekdays=WEEK))
    assert people["people_on_busiest_day"] == 13 and people["total_man_days"] == 8 * 5 + 4 * 8
    changed = [*ROWS[:2], {**ROWS[2], "duration_days": _fig(4)}]
    assert _ok(primavera.build(rows=changed))["project_duration"] == 11
    again = _ok(primavera.build(rows=ROWS, work_weekdays=WEEK, project_start="2026-02-02"))
    assert again == out


def test_rows_that_cannot_be_built_are_named_and_the_rest_stand(primavera):
    rows = [*ROWS, {"id": "R4", "name": "No basis", "duration_days": {"value": 5}}, {"id": "R5", "name": "After", "duration_days": _fig(1), "predecessors": ["R4"]},
            {"id": "R6", "name": "Half", "quantity": _fig(10)}, {"id": "R7", "name": "Minus", "duration_days": _fig(-2)}]
    out = _ok(primavera.build(rows=rows))
    assert set(out["refused"]) == {"R4", "R5", "R6", "R7"} and out["complete"] is False
    assert "basis" in out["refused"]["R4"][0] and "R4" in out["refused"]["R5"][0] and "crew" in out["refused"]["R6"][0]


@pytest.mark.parametrize("rows", [None, [], "   ", 12345, [{}], [5], [{"id": "a", "name": "b"}]])
def test_no_rows_build_nothing(primavera, rows):
    out = primavera.build(rows=rows)
    assert out["status"] == "refused" and out["reason"]


# ---------- Excel ----------
def test_the_simple_sheet(primavera, tmp_path):
    out = _ok(primavera.write_excel(content=yard_xer(), output_path=str(tmp_path / "plan.xlsx")))
    book = load_workbook(out["file"])
    rows = {r[0]: r for r in book["Schedule"].iter_rows(min_row=2, max_col=7, values_only=True) if r[0]}
    assert rows["A1010"][2] == 5 and rows["A1010"][4].date().isoformat() == "2026-03-09" and rows["A1010"][6] == "YES"
    assert [r[1] for r in book["Manpower"].iter_rows(min_row=2, values_only=True)] == [8, 8]
    named = _ok(primavera.write_excel(activities=[{"id": "=1+1", "name": '=HYPERLINK("x")', "duration": 1}], output_path=str(tmp_path / "b.xlsx")))
    cell = load_workbook(named["file"])["Schedule"]["B2"]
    assert cell.value == '=HYPERLINK("x")' and cell.data_type == "s", "a name is text, never a formula"


def test_the_cost_loaded_workbook_adds_up(primavera, tmp_path):
    out = _ok(primavera.write_excel(content=yard_xer(), kind="cost_loaded", output_path=str(tmp_path / "cost.xlsx")))
    # week one: 3 of 5 days of 1000.01 and 2 of 3 of 300; week two takes what is left and the stone
    assert out["cost_by_period"] == ["800.00", "555.51"] and out["total_cost"] == "1355.51" and out["currency"] == "SAR"
    assert out["total_man_days"] == 34 and out["people_on_busiest_day"] == 8
    book = load_workbook(out["file"])
    assert book.sheetnames == ["L2 Schedule", "Cost Loading", "Manpower Histogram", "Milestones", "Summary"]
    loading = book["Cost Loading"]
    assert [loading.cell(4, c).value for c in (4, 6)] == [21, 800] and loading["G5"].value == "=G4+F5" and len(loading._charts) == 1
    schedule = book["L2 Schedule"]
    last = 3 + 5
    assert schedule.cell(last + 1, 14).value == f"=SUM(N4:N{last})"
    assert round(sum(schedule.cell(r, 14).value or 0 for r in range(4, last + 1)), 2) == 1355.51
    people = book["Manpower Histogram"]
    assert sum((people.cell(r, 3).value or 0) * (people.cell(r, 4).value or 0) for r in range(4, last + 1)) == 34
    assert any(row[0] == "Ready" for row in book["Milestones"].iter_rows(values_only=True))


def test_each_coin_of_a_cost_lands_in_a_period(primavera, tmp_path):
    out = _ok(primavera.write_excel(activities=CHAIN, kind="cost_loaded", currency="EUR", work_weekdays=[0, 1, 2],
                                    output_path=str(tmp_path / "c.xlsx")))
    # three-day weeks: 100 is 60 and 40; 50.01 over three days is a day in week two and two in week three
    assert out["cost_by_period"] == ["60.00", "56.67", "33.34"] and out["total_cost"] == "150.01"
    days = _ok(primavera.write_excel(activities=CHAIN, kind="cost_loaded", currency="EUR", output_path=str(tmp_path / "d.xlsx")))
    assert days["period"] == "working day" and days["periods"] == 8 and days["cost_by_period"][:2] == ["20.00", "20.00"]


@pytest.mark.parametrize("given,reason", [
    ({}, "output_path"), ({"output_path": "x.txt"}, ".xlsx"), ({"output_path": "no/such/folder/x.xlsx"}, "no folder"), ({"output_path": 5}, "output_path is 5"),
    ({"output_path": "x.xlsx", "kind": "fancy"}, "fancy"), ({"output_path": "x.xlsx", "kind": "cost_loaded"}, "currency"),
    ({"output_path": "x.xlsx", "kind": "cost_loaded", "currency": "dollars"}, "three letters"),
    ({"output_path": "x.xlsx", "kind": "cost_loaded", "currency": "EUR", "activities": [{"id": "a", "duration": 2}]}, "cost"),
    ({"output_path": "x.xlsx", "kind": "cost_loaded", "currency": "EUR", "activities": [{"id": "a", "duration": 2, "cost": -1}]}, "zero or more"),
    ({"output_path": "x.xlsx", "activities": []}, "empty"),
])
def test_a_workbook_that_cannot_be_written_is_refused(primavera, given, reason, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = primavera.write_excel(**{"activities": CHAIN, **given})
    assert out["status"] == "refused" and reason in out["reason"], out
    assert not list(tmp_path.iterdir()), "nothing is left behind"


# ---------- run, and the Store's door ----------
@pytest.mark.parametrize("given", [{}, {"action": None}, {"action": "   "}, {"action": 12345}, {"action": "forecast"}, {"input": {}}])
def test_a_call_without_an_action_is_refused(block, given):
    out = block.run(**given)
    assert out["status"] == "refused" and "critical_path" in out["reason"]


def test_run_takes_the_action_and_its_inputs(block):
    assert block.run(action="critical_path", activities=CHAIN)["project_duration"] == 8
    assert block.run(input={"action": "critical_path", "content": depot_xml()})["project_duration"] == 8


@pytest.mark.asyncio
async def test_the_store_answers_as_the_folder_does(primavera):
    from app.blocks.primavera import PrimaveraBlock

    door = PrimaveraBlock()
    assert await door.process({"action": "critical_path", "content": yard_xer()}, {}) == primavera.critical_path(content=yard_xer())
    envelope = await door.execute({"content": yard_xer(data_date="2026-03-08 07:00")}, {"action": "look_ahead", "weeks": 1})
    assert envelope["status"] == "success" and envelope["result"]["count"] == 5
    strange = await door.execute({"content": yard_xer(data_date="2026-03-08 07:00")}, {"action": "look_ahead", "weeks": 1, "session_id": "s"})
    assert strange["status"] == "error" and "session_id" in strange["result"]["error"]
    for nothing in ({}, None, 12345, {"text": "  "}, {"action": "critical_path"}, {"action": "build", "rows": []}):
        envelope = await door.execute(nothing, {})
        assert envelope["status"] == "error" and envelope["result"]["error"], nothing


def test_every_action_on_the_card_is_the_code_s():
    from block_registry.primavera.kprimavera import ACTIONS

    card = json.loads((ROOT / "block_registry" / "primavera" / "block.json").read_text(encoding="utf-8"))
    inputs = {i["name"]: i for i in card["inputs"]}
    assert set(inputs["action"]["options"]) == set(ACTIONS)
    assert set(inputs) - {"action"} == {name for _work, known in ACTIONS.values() for name in known}


# ---------- found by a second pair of eyes ----------
def test_a_xer_cut_short_is_refused_wherever_it_was_cut(primavera):
    """Cut after its second activity the 8.5 day programme passed for one of 2 days, and nothing said so."""
    whole = yard_xer()
    assert _ok(primavera.critical_path(content=whole))["project_duration"] == 8.5
    for part in range(1, 20):
        out = primavera.critical_path(content=whole[: len(whole) * part // 20])
        assert out["status"] == "refused", part
    half = primavera.read(content=two_projects_xer().split("%E")[0], project="NORTH")
    assert half["status"] == "refused" and "cut short" in half["reason"]


def test_a_duration_past_any_calendar_is_refused_in_plain_words(primavera):
    out = primavera.critical_path(activities=[{"id": "a", "duration": 10**9}])
    assert out["status"] == "refused" and "more than any calendar holds" in out["reason"]
    assert "pydantic" not in out["reason"] and "validation error" not in out["reason"]
