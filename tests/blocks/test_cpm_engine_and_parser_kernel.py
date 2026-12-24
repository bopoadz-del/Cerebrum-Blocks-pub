"""cpm_engine and primavera_parser stand on the primavera block's code: the faults their own copies had, and that the
kernel is one. The figures are worked out by hand; ``primavera_files`` says how."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.blocks.as_the_program import by_the_program
from app.blocks.cpm_engine import CpmEngineBlock
from app.blocks.primavera_parser import PrimaveraParserBlock
from tests.blocks.primavera_files import (
    clndr_data,
    depot_xml,
    table,
    two_projects_xer,
    yard_xer,
)

ROOT = Path(__file__).resolve().parents[2]
WEEK = [0, 1, 2, 3, 4]
CREWS = [{"id": "a", "duration": 2, "resources": [{"trade": "steel", "count": 5}]},
         {"id": "b", "duration": 2, "predecessors": [{"predecessor_id": "a"}], "resources": [{"trade": "form", "count": 6}]},
         {"id": "c", "duration": 8}]


def engine(**given):
    return asyncio.run(CpmEngineBlock().process(given))


def parse(tmp_path, text, name="plan.xer", **given):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8", newline="")
    return asyncio.run(PrimaveraParserBlock().process(by_the_program({"file_path": str(path), **given})))


def test_there_is_one_kernel():
    import app.lib.pm_computations as named
    import app.schemas.cpm as models
    from block_registry.primavera.kprimavera import CPMInput, compute_cpm

    assert named.compute_cpm is compute_cpm and models.CPMInput is CPMInput
    for path in (ROOT / "app").rglob("*.py"):
        assert "late_finish_day" not in path.read_text(encoding="utf-8") or "containers" in path.parts, f"{path} holds a second pass"


# ---------- primavera_parser ----------
@pytest.mark.parametrize("text,reason", [
    ("Minutes of the meeting of 3 March", "%T"), ("   \n ", "empty"), ("12345", "%T"),
    ("%T\tPROJECT\n%F\tproj_id\n%R\t1\n%E", "TASK"), (depot_xml().decode(), "XML"),
])
def test_a_file_that_is_no_schedule_is_no_success(tmp_path, text, reason):
    out = parse(tmp_path, text)
    assert out["status"] == "error" and reason in out["error"], out


@pytest.mark.parametrize("hours,days", [(10, 10), (12.5, 8)])
def test_days_are_those_of_the_activity_s_own_calendar(tmp_path, hours, days):
    text = "\n".join([*table("CALENDAR", ["clndr_id", "clndr_name", "day_hr_cnt"], [[1, "Long", hours]]),
                      *table("TASK", ["task_id", "task_code", "clndr_id", "target_drtn_hr_cnt", "remain_drtn_hr_cnt", "total_float_hr_cnt"],
                             [[1, "A", 1, 100, 50, 25]]), "%E"])
    out = parse(tmp_path, text)
    activity = out["activities"][0]
    assert activity["original_duration_days"] == days == out["cpm"]["total_duration_days"]
    assert (activity["remaining_duration_days"], activity["total_float_days"]) == (50 / hours, 25 / hours)


def test_a_file_with_two_projects_is_answered_for_the_one_that_is_named(tmp_path):
    out = parse(tmp_path, two_projects_xer())
    assert out["status"] == "error" and "NORTH" in out["error"] and "SOUTH" in out["error"]
    assert parse(tmp_path, two_projects_xer(), project="NORTH")["cpm"]["total_duration_days"] == 5
    assert parse(tmp_path, two_projects_xer(), project="SOUTH")["critical_path"] == ["A", "B"]


def test_the_parser_reads_a_half_day_the_week_and_the_band(tmp_path):
    out = parse(tmp_path, yard_xer())
    assert out["cpm"]["total_duration_days"] == 8.5 and out["critical_path"] == ["A1000", "A1010", "A1020", "M9000"]
    assert out["cpm"]["near_critical_activity_ids"] is None and "near_critical_band_days" in " ".join(out["notes"])
    assert out["calendars_parsed"]["1"]["work_weekdays"] == [0, 1, 2, 3, 6]
    assert parse(tmp_path, yard_xer(), near_critical_band_days=2.5)["cpm"]["near_critical_activity_ids"] == ["A1030"]
    assert parse(tmp_path, yard_xer(), near_critical_band_days=2)["cpm"]["near_critical_activity_ids"] == []
    assert parse(tmp_path, yard_xer(), near_critical_band_days=-1)["status"] == "error"


def test_the_level_of_a_wbs_is_its_depth(tmp_path):
    nodes = table("PROJWBS", ["wbs_id", "proj_id", "wbs_short_name", "parent_wbs_id", "seq_num"],
                  [[70, 7, "TOP", "", 100], [71, 7, "MID", 70, 100], [72, 7, "LOW", 71, 300], [80, 7, "SIDE", 70, 200]])
    lines = [line for line in yard_xer().split("\r\n") if "\tGRD\t" not in line and "PROJWBS" not in line and "wbs_short_name" not in line]
    out = parse(tmp_path, "\r\n".join([lines[0], *nodes, *lines[1:]]))
    assert {w["code"]: w["level"] for w in out["wbs"]} == {"TOP": 0, "MID": 1, "LOW": 2, "SIDE": 1}


@pytest.mark.parametrize("given", [12345, None, {}, "   ", {"file_path": 3}, {"file_path": "none.xer"}, {"file_path": "."}])
def test_no_file_is_refused(given):
    out = asyncio.run(PrimaveraParserBlock().process(by_the_program(given)))
    assert out["status"] == "error" and out["error"]


def test_the_construction_container_reads_through_it(tmp_path):
    from app.containers.construction import ConstructionContainer

    paths = []
    for name, text in (("base", yard_xer()), ("late", yard_xer().replace("2026-03-09 18:00", "2026-03-11 18:00"))):
        paths.append(tmp_path / f"{name}.xer")
        paths[-1].write_text(text, encoding="utf-8")
    container = ConstructionContainer()
    container.wire("primavera_parser", PrimaveraParserBlock())
    out = asyncio.run(container.parse_primavera_schedule({}, {"file_path": str(paths[1]), "baseline_file": str(paths[0])}))
    assert out["status"] == "success", out
    assert out["delay_analysis"]["total_delay_days"] == 2
    wbs = asyncio.run(container.generate_wbs({"brief": "a warehouse"}, {"target_count": 40}))
    assert "cpm_error" not in wbs and wbs["summary"]["total_duration_days"] > 0


# ---------- cpm_engine ----------
def test_two_crews_that_never_meet_are_not_added_together():
    out = engine(action="histogram", activities=CREWS, work_weekdays=WEEK)
    assert out["status"] == "ok" and out["result"]["peak_total"] == 6 and out["result"]["peak_day"] == 2
    meet = [CREWS[0], {**CREWS[1], "predecessors": [{"predecessor_id": "a", "type": "SS", "lag": 1}]}]
    assert engine(action="histogram", activities=meet, work_weekdays=WEEK)["result"]["peak_total"] == 11


def test_no_week_no_dates():
    asked = engine(action="compute", activities=CREWS, project_start="2026-02-01")
    assert asked["status"] == "refused" and "work_weekdays" in asked["error"]
    assert engine(action="histogram", activities=CREWS)["status"] == "refused"
    for week, finish in (([6, 0, 1, 2, 3], "2026-02-10"), (WEEK, "2026-02-11")):  # the last of 8 days from 1 February, a Sunday
        out = engine(action="compute", activities=CREWS, project_start="2026-02-01", work_weekdays=week)["result"]
        assert next(r for r in out["results"] if r["id"] == "c")["last_worked_day"] == finish
    later = engine(action="compute", activities=CREWS, project_start="2026-02-01", work_weekdays=WEEK, holidays=["2026-02-03", "2026-02-04"])
    assert next(r for r in later["result"]["results"] if r["id"] == "c")["last_worked_day"] == "2026-02-13"


def test_the_band_is_the_caller_s():
    assert engine(activities=CREWS)["result"]["near_critical"] is None
    assert "near_critical_band_days" in engine(activities=CREWS)["result"]["not_given"]
    assert engine(activities=CREWS, near_critical_band_days=4)["result"]["near_critical"] == ["a", "b"]
    assert engine(activities=CREWS, near_critical_band_days=3)["result"]["near_critical"] == []
    assert engine(activities=CREWS, near_critical_band_days="wide")["status"] == "refused"


def test_what_a_file_gives_goes_into_the_histogram():
    full = engine(action="parse_xer_full", text=yard_xer())["result"]
    labour = [r for r in full["task_resources"] if full["resources"][r["rsrc_id"]]["type"] == "RT_Labor"]
    network = [a for a in full["activities"] if a["type"] != "level_of_effort"]
    out = engine(action="histogram", activities=network, task_resources=labour, work_weekdays=full["calendars_parsed"]["1"]["work_weekdays"])
    assert out["result"]["peak_total"] == 8 and out["result"]["total_manhours"] == 340


@pytest.mark.parametrize("given,status", [
    ({"action": "lookahead", "activities": [], "as_of": "2026-01-01"}, "refused"), ({"action": "lookahead"}, "refused"),
    ({"action": "lookahead", "activities": [{"id": "a", "start": "2026-01-01"}], "window_days": "two"}, "refused"),
    ({"action": "compute", "activities": "abc"}, "refused"), ({"action": "compute", "activities": [{"id": "a"}]}, "refused"),
    ({"action": "compute", "activities": [{"id": "a", "duration": -3}]}, "refused"),
    ({"action": "compress", "activities": CREWS, "reductions": {}}, "refused"),
    ({"action": "compress", "activities": CREWS, "reductions": {"a": 9}}, "refused"),
    ({"action": "compress", "activities": CREWS, "reductions": {"a": "one"}}, "refused"),
    ({"action": "write_excel", "activities": CREWS, "path": "no/such/folder/a.xlsx"}, "refused"),
])
def test_bad_input_is_refused_and_the_envelope_says_so(given, status):
    out = engine(**given)
    assert out["status"] == status and out["error"], out
    envelope = asyncio.run(CpmEngineBlock().execute(given, {}))
    assert envelope["status"] == "error", "a refusal is not handed on as a success"


def test_the_adapter_gives_the_reason():
    spec = importlib.util.spec_from_file_location("cpm_adapter", ROOT / "block_registry" / "cpm_engine" / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    assert adapter.run(activities=CREWS)["result"]["project_duration"] == 8
    with pytest.raises(RuntimeError, match="No activities"):
        adapter.run(activities=[])


@pytest.mark.parametrize("data", ["(0||CalendarData()(", "nonsense", clndr_data({}).replace("DaysOfWeek", "Other")])
def test_a_calendar_that_cannot_be_read_is_named_not_guessed(data):
    good = clndr_data({d: [("07:00", "12:00"), ("13:00", "18:00")] for d in (1, 2, 3, 4, 5)}, {"2026-03-10": [], "2026-03-13": [("07:00", "12:00"), ("13:00", "18:00")]})
    assert good in yard_xer()
    out = engine(action="parse_xer_full", text=yard_xer().replace(good, data))["result"]
    assert out["calendars_parsed"]["1"]["work_weekdays"] is None and "cannot be read" in " ".join(out["notes"])


# ---------- outside the Store ----------
def test_the_two_blocks_run_beside_the_primavera_folder_and_nothing_else(tmp_path):
    """In a new process, from folders copied out, with the Store not on the path; each twice in a row."""
    leave = shutil.ignore_patterns("__pycache__")
    for name in ("cpm_engine", "primavera_parser"):
        shutil.copytree(ROOT / "block_registry" / name, tmp_path / "alone" / name, ignore=leave)
        shutil.copytree(ROOT / "block_registry" / name, tmp_path / "vendor" / name, ignore=leave)
        card = json.loads((ROOT / "block_registry" / name / "block.json").read_text(encoding="utf-8"))
        assert card["requires"] == ["primavera"]
    shutil.copytree(ROOT / "block_registry" / "primavera", tmp_path / "vendor" / "primavera", ignore=leave)
    (tmp_path / "plan.xer").write_text(yard_xer(), encoding="utf-8")
    calls = {
        "cpm_engine": ("run(activities=[{'id': 'a', 'duration': 2}, {'id': 'b', 'duration': 3, 'predecessors': ['a']}])['result']['project_duration']", "5"),
        "primavera_parser": ("run(file_path='plan.xer')['critical_path']", "['A1000', 'A1010', 'A1020', 'M9000']"),
    }
    for name, (call, result) in calls.items():
        for place in ("vendor", "alone"):
            code = (f"import sys; sys.path = [p for p in sys.path if p]; sys.path.insert(0, r'{tmp_path / place / name}')\n"
                    f"from block import run\nprint({call}); print({call})\n"
                    "assert not [m for m in sys.modules if m.split('.')[0] in ('app', 'block_registry')]")
            done = subprocess.run([sys.executable, "-I", "-B", "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120, check=False)
            if place == "vendor":
                assert done.returncode == 0 and done.stdout.split("\n")[:2] == [result, result], done.stderr
            else:
                assert done.returncode != 0 and "put the primavera block's folder at" in done.stderr
