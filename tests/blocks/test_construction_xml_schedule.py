"""The construction container reads a P6 XML export by the primavera block's code, in the shape its own steps take."""

from __future__ import annotations

import asyncio

import pytest

from app.blocks.primavera_parser import PrimaveraParserBlock
from app.containers.construction import ConstructionContainer
from tests.blocks.primavera_files import depot_xml, yard_xer

FIELDS = {"id", "name", "start", "finish", "duration", "total_float", "percent_complete"}


@pytest.fixture
def container():
    made = ConstructionContainer()
    made.wire("primavera_parser", PrimaveraParserBlock())
    return made


def _put(tmp_path, content, name="depot.xml"):
    path = tmp_path / name
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return str(path)


def _with_floats(xml: bytes, **floats) -> bytes:
    """Total float in hours, as P6 writes it, on the activities named."""
    for code, hours in floats.items():
        xml = xml.replace(f"<Id>{code}</Id>".encode(), f"<Id>{code}</Id><TotalFloat>{hours}</TotalFloat>".encode())
    return xml


def _ask(container, path, **params):
    return asyncio.run(container.parse_primavera_schedule({}, {**params, "file_path": path}))


def test_the_activities_of_the_file_are_there(container, tmp_path):
    """It looked for fields P6 does not write, and answered success with no activity."""
    out = container._parse_xml_schedule(_put(tmp_path, _with_floats(depot_xml(), B1=0, B3=16)))
    assert (out["status"], out["file_type"], out["project_name"], out["data_date"]) == ("success", "xml", "DEPOT", "2026-06-01T08:00:00")
    rows = {a["id"]: a for a in out["activities"]}
    assert set(rows) == {"B1", "B2", "B3", "B4"} and all(FIELDS <= set(a) for a in rows.values())
    first = rows["B1"]
    assert (first["name"], first["start"], first["finish"], first["duration"], first["total_float"]) == ("Work B1", "2026-06-01", "2026-06-08", 40, 0)
    assert rows["B3"]["total_float"] == 2


def test_a_figure_the_file_does_not_hold_is_none_and_never_0(container, tmp_path):
    xml = depot_xml().replace(b"<HoursPerDay>8</HoursPerDay>", b"").replace(b"<StandardWorkWeek>", b"<Old>").replace(b"</StandardWorkWeek>", b"</Old>")
    xml = xml.replace(b"<FinishDate>2026-06-09T17:00:00</FinishDate>", b"")
    rows = {a["id"]: a for a in container._parse_xml_schedule(_put(tmp_path, xml))["activities"]}
    assert (rows["B1"]["duration"], rows["B1"]["total_float"], rows["B1"]["percent_complete"], rows["B4"]["finish"]) == (None,) * 4
    given = container._parse_xml_schedule(_put(tmp_path, xml), hours_per_day=8)["activities"]
    assert {a["id"]: a["duration"] for a in given}["B1"] == 40


def test_the_whole_answer_by_the_floats_of_the_file(container, tmp_path):
    out = _ask(container, _put(tmp_path, _with_floats(depot_xml(), B1=0, B2=0, B3=16, B4=16)), include_details=True)
    assert out["status"] == "success" and out["critical_path"]["activities"] == ["B1", "B2"]
    assert out["critical_path"]["path_duration"] == 10  # 1 to 11 June
    assert (out["summary"]["total_activities"], out["summary"]["total_float_average"]) == (4, 1.0)
    assert len(out["detailed_activities"]) == 4


def test_without_floats_no_activity_is_called_critical_and_nothing_crashes(container, tmp_path):
    out = _ask(container, _put(tmp_path, depot_xml()))
    assert out["status"] == "success" and out["critical_path"]["activities"] == [] and out["critical_path"]["path_duration"] is None
    assert out["summary"]["total_float_average"] is None and out["summary"]["project_duration"] == 10
    assert any("no total float" in note for note in out["notes"])
    assert out["schedule_risks"] == [] and not any("tightly" in r for r in out["recommendations"])  # an average of 0 was made up


def test_milestones_bear_an_activity_without_a_name_or_a_date(container, tmp_path):
    xml = depot_xml().replace(b"<Name>Work B1</Name>", b"").replace(b"Work B4", b"Handover").replace(b"<StartDate>2026-06-09T08:00:00</StartDate>", b"")
    out = _ask(container, _put(tmp_path, xml))
    assert out["milestones"] == [{"id": "B4", "name": "Handover", "date": "2026-06-09"}]


def test_a_baseline_is_compared(container, tmp_path):
    late = depot_xml().replace(b"<FinishDate>2026-06-11T17:00:00</FinishDate>", b"<FinishDate>2026-06-15T17:00:00</FinishDate>")
    base = _put(tmp_path, depot_xml(), "base.xml")
    out = _ask(container, _put(tmp_path, late), baseline_file=base)
    (moved,) = out["delay_analysis"]["delayed_activities"]
    assert (moved["activity_id"], moved["type"], moved["delay_days"]) == ("B2", "finish_delay", 4)
    missing = late.replace(b"<Id>B3</Id>", b"<Id>B9</Id>").replace(b"<StartDate>2026-06-01T08:00:00</StartDate>", b"")
    changed = _ask(container, _put(tmp_path, missing), baseline_file=base)["delay_analysis"]
    assert [a["id"] for a in changed["new_activities"]] == ["B9"] and [a["id"] for a in changed["deleted_activities"]] == ["B3"]


def test_a_baseline_that_cannot_be_read_is_an_error_and_not_left_out(container, tmp_path):
    good, bad = _put(tmp_path, depot_xml()), _put(tmp_path, b"<a/>", "bad.xml")
    out = _ask(container, good, baseline_file=bad)
    assert out["status"] == "error" and out["error"].startswith("baseline_file:")


@pytest.mark.parametrize("content,says", [
    (b"", "empty"), (b"   \n", "empty"), (depot_xml()[:900], "cannot be read"), (b"<html><body>Sign in</body></html>", "no Primavera activities"),
    (b'<?xml version="1.0"?><APIBusinessObjects><Project><Id>X</Id></Project></APIBusinessObjects>', "no Primavera activities"),
    (b"<Project xmlns='http://schemas.microsoft.com/project'><Tasks><Task><ID>1</ID></Task></Tasks></Project>", "no Primavera activities"),
    (b"just words", ""), (b'<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>', "document type"), (yard_xer().encode(), ".xer"),
])
def test_what_is_no_schedule_is_an_error_in_words(container, tmp_path, content, says):
    for out in (container._parse_xml_schedule(_put(tmp_path, content)), _ask(container, _put(tmp_path, content))):
        assert out["status"] == "error" and says in out["error"] and "activities" not in out


@pytest.mark.parametrize("path", ["nowhere.xml", "."])
def test_no_file_is_an_error(container, path):
    assert container._parse_xml_schedule(path)["status"] == "error"


def test_a_xer_gives_the_same_shape_and_the_same_none(container, tmp_path):
    text = yard_xer().replace("\t85\t85\t0\t", "\t85\t85\t\t")  # the last activity states no float
    out = asyncio.run(container._parse_xer_file(_put(tmp_path, text, "yard.xer")))
    rows = {a["id"]: a for a in out["activities"]}
    assert all(FIELDS <= set(a) for a in rows.values()) and rows["A1010"]["duration"] == 40
    assert rows["L0001"]["total_float"] is None and rows["A1000"]["percent_complete"] is None
    assert "L0001" not in _ask(container, _put(tmp_path, text, "yard.xer"))["critical_path"]["activities"]
