"""vdc_clash_detection and vdc_bcf_export: figures worked out by hand, the chain between them, and what each refuses."""

from __future__ import annotations

import asyncio
import json
import math
import uuid
import zipfile
from xml.etree import ElementTree as ET

import pytest

from tests.blocks.as_the_program import by_the_program
from app.blocks.vdc_bcf_export import VdcBcfExportBlock
from app.blocks.vdc_clash_detection import VdcClashDetectionBlock


def box(ident, kind, low, high, discipline=None):
    return {"id": ident, "element_type": kind, "discipline": discipline, "min": low, "max": high}


def detect(given, **params):
    return asyncio.run(VdcClashDetectionBlock().process(given, params))


def export(given, **params):
    return asyncio.run(VdcBcfExportBlock().process(by_the_program(given), params))


# a column 0.4 x 0.4 x 3 that stands 0.1 m into a wall 5 x 0.2 x 3: they share 0.4 x 0.1 x 3 = 0.12 m3, 0.1 m deep
COLUMN = box("col", "IfcColumn", [1.0, 0.1, 0.0], [1.4, 0.5, 3.0], "structural")
WALL = box("wall", "IfcWall", [0.0, 0.0, 0.0], [5.0, 0.2, 3.0], "architectural")
# a duct ten metres long, 0.5 x 0.5, straight through that wall: 0.5 x 0.2 x 0.5 = 0.05 m3, 0.2 m deep
DUCT = box("duct", "IfcDistributionElement", [2.0, -5.0, 2.0], [2.5, 5.0, 2.5])


@pytest.mark.parametrize("pair,kind,volume,depth,center", [
    ([COLUMN, WALL], "hard_clash", 0.12, 0.1, [1.2, 0.15, 1.5]),
    ([WALL, DUCT], "clearance", 0.05, 0.2, [2.25, 0.1, 2.25]),
])
def test_an_overlap_has_its_volume_its_depth_and_its_place(pair, kind, volume, depth, center):
    out = detect({"elements": pair})
    assert out["status"] == "ok" and len(out["clashes"]) == 1
    clash = out["clashes"][0]
    assert clash["clash_type"] == kind and clash["intersection_volume"] == pytest.approx(volume)
    assert clash["penetration_depth"] == pytest.approx(depth) and clash["intersection_center"] == pytest.approx(center) and clash["distance"] == 0


@pytest.mark.parametrize("off,found", [(0.03, True), (0.049, True), (0.05, False), (1.0, False)])
def test_a_duct_nearer_to_a_wall_than_the_clearance_is_found(off, found):
    duct = box("duct", "IfcDistributionElement", [2.0, 0.2 + off, 2.0], [2.5, 0.7 + off, 2.5])
    out = detect({"elements": [WALL, duct]})
    assert bool(out["clashes"]) is found
    if found:
        clash = out["clashes"][0]
        assert clash["distance"] == pytest.approx(off) and clash["penetration_depth"] == 0 and clash["clearance_required"] == 0.05


def test_an_overlap_no_rule_speaks_of_is_shown_and_not_judged():
    rail = box("rail", "IfcRailing", [2.0, -1.0, 1.0], [2.1, 1.0, 1.1])
    out = detect({"elements": [WALL, rail, COLUMN]})
    assert out["overlaps_without_a_rule"] == [["rail", "wall"]] and [c["element_a"] for c in out["clashes"]] == ["wall"]


@pytest.mark.parametrize("kind", ["IfcDuctSegment", "IfcPipeSegment", "IfcFlowSegment", "IfcCableCarrierSegment", "IfcPump", "IFCPIPEFITTING", " IfcSensor "])
@pytest.mark.parametrize("built", ["IfcWall", "IfcWallStandardCase", "IfcSlab"])
def test_a_rule_holds_for_every_kind_of_its_classes(kind, built):
    """Only the parent's own name was matched, so a duct 3 cm from a wall was no clash and nothing said so."""
    near = box("mep", kind, [2.0, 0.23, 1.0], [2.5, 0.7, 1.5])
    out = detect({"elements": [{**WALL, "element_type": built}, near]})
    assert [(c["clash_type"], c["distance"]) for c in out["clashes"]] == [("clearance", pytest.approx(0.03))] and out["types_not_known"] == []


@pytest.mark.parametrize("column,wall,found", [
    ({"discipline": "Structural"}, {"discipline": "ARCHITECTURAL"}, True), ({}, {"element_type": "IfcWallElementedCase"}, True), ({"element_type": "IfcBeamStandardCase"}, {"element_type": "IFCWALLSTANDARDCASE"}, True),
    ({"discipline": None}, {}, False), ({"discipline": "architectural"}, {"discipline": "structural"}, False), ({"element_type": "IfcMember"}, {}, False),
])
def test_a_structural_member_in_an_architectural_wall_is_critical_however_it_is_written(column, wall, found):
    out = detect({"elements": [{**COLUMN, **column}, {**WALL, **wall}]})
    assert [c["severity"] for c in out["clashes"]] == (["critical"] if found else []) and bool(out["overlaps_without_a_rule"]) is not found


def test_an_element_of_no_known_class_is_named():
    out = detect({"elements": [WALL, box("a", "Duct", [2, 0.21, 1], [3, 1, 2]), box("b", None, [8, 0, 0], [9, 1, 1]), box("c", 7, [18, 0, 0], [19, 1, 1])]})
    assert out["status"] == "ok" and out["types_not_known"] == ["a", "b", "c"] and out["clashes"] == []


def test_the_class_tree_is_the_one_of_the_ifc_schemas():
    wrapper = pytest.importorskip("ifcopenshell.ifcopenshell_wrapper")
    from block_registry.vdc_clash_detection.boxclash import kinds_of

    for name in ("IFC2X3", "IFC4", "IFC4X3_ADD2"):
        schema = wrapper.schema_by_name(name)
        for one in schema.entities():
            chain, above = [], one
            while above is not None:
                chain.append(above.name())
                above = above.supertype()
            if "IfcProduct" in chain:
                assert set(chain[: chain.index("IfcProduct") + 1]) <= kinds_of(one.name()), one.name()
    assert kinds_of("IfcWallType") == kinds_of("IfcOwnerHistory") == frozenset()


def test_what_is_no_box_is_named_and_the_rest_is_compared():
    out = detect({"elements": [COLUMN, WALL, 7, {"id": "x"}, {**WALL}, box("back", "IfcWall", [1, 1, 1], [0, 2, 2]), box("nan", "IfcWall", [0, 0, math.nan], [1, 1, 1])]})
    assert out["total_elements_checked"] == 2 and len(out["clashes"]) == 1 and out["skipped"] == [None, "x", "wall", "back", "nan"]
    said = " ".join(out["skipped_reasons"])
    assert all(w in said for w in ("number 3 is not an object", "needs min and max", "id of another", "more than its max"))


@pytest.mark.parametrize("given,said", [
    (None, "elements is missing"), ({}, "elements is missing"), ("   ", "must be an object"), (12345, "must be an object"), ([], "must be an object"), ([COLUMN, WALL], "must be an object"),
    ({"elements": []}, "empty list"), ({"elements": 5}, "must be a list"), ({"elements": "walls"}, "must be a list"), ({"elements": [COLUMN]}, "Two boxes are needed"),
    ({"elements": [1, 2]}, "none can be used"), ({"elements": [COLUMN, WALL], "action": "fix"}, "Unknown action"), ({"elements": [COLUMN, WALL], "action": 3}, "Unknown action"),
])
def test_nothing_to_compare_is_refused(given, said):
    out = detect(given)
    assert out["status"] == "error" and said in out["error"] and "clashes" not in out


# ---------- the BCF file ----------
def _read(path):
    with zipfile.ZipFile(path) as zf:
        assert zf.testzip() is None
        return {n: zf.read(n) for n in zf.namelist()}


def test_the_clashes_found_become_a_file_a_bcf_program_can_read(tmp_path):
    clashes = detect({"elements": [COLUMN, WALL, DUCT]})["clashes"]
    assert len(clashes) == 2
    out = export({"clashes": clashes, "output_path": str(tmp_path / "new" / "issues.bcfzip"), "author": "Ana"})
    assert out["status"] == "ok" and out["topics"] == 2 and out["snapshot_written"] is False
    json.dumps(out)
    files = _read(out["output_path"])
    assert ET.fromstring(files["bcf.version"]).get("VersionId") == "2.1"
    guid = out["topic_guids"]["col|wall|hard_clash"]
    assert str(uuid.UUID(guid)) == guid
    markup = ET.fromstring(files[f"{guid}/markup.bcf"])
    topic = markup.find("Topic")
    assert topic.get("Guid") == guid and topic.findtext("Title") == "col vs wall" and topic.findtext("Priority") == "critical"
    assert topic.findtext("CreationAuthor") == "Ana" and topic.findtext("CreationDate") and "volume=0.12" in topic.findtext("Description")
    # the order the BCF 2.1 schema asks for
    assert [e.tag for e in topic] == ["Title", "Priority", "CreationDate", "CreationAuthor", "Description"]
    assert markup.find("Viewpoints").findtext("Viewpoint") == "viewpoint.bcfv"
    cam = ET.fromstring(files[f"{guid}/viewpoint.bcfv"]).find("PerspectiveCamera")
    at = [float(cam.find("CameraViewPoint").findtext(a)) for a in "XYZ"]
    assert at == pytest.approx([1.2 + 5, 0.15 + 5, 1.5 + 3])
    # it looks from there back at the clash: (-5, -5, -3) over the root of 59
    assert [float(cam.find("CameraDirection").findtext(a)) for a in "XYZ"] == pytest.approx([v / math.sqrt(59) for v in (-5, -5, -3)])


def test_a_snapshot_an_ifc_id_and_a_guid_of_the_callers_are_kept(tmp_path):
    own, png = str(uuid.uuid4()), b"\x89PNG\r\n\x1a\n" + b"0" * 20
    ident = "3miETnfYrDHfZo4rcEcZTW"
    out = export({"clashes": [{"id": own, "title": "Pipe in wall", "element_a": ident, "element_b": "wall", "intersection_center": [0, 0, 0], "snapshot_png": png}],
                  "output_path": str(tmp_path / "a.bcfzip")})
    files = _read(out["output_path"])
    assert out["topic_guids"] == {own: own} and out["snapshot_written"] is True and files[f"{own}/snapshot.png"] == png
    assert [c.get("IfcGuid") for c in ET.fromstring(files[f"{own}/viewpoint.bcfv"]).iter("Component")] == [ident]


def test_a_clash_without_a_severity_is_given_no_priority_and_is_named(tmp_path):
    """It was written as "normal", which nobody had said."""
    clashes = [{"id": "a", "title": "A", "intersection_center": [0, 0, 0]}, {"id": "b", "title": "B", "intersection_center": [1, 0, 0], "severity": "low"}, {"id": "c", "title": "C", "intersection_center": [2, 0, 0], "severity": ""}]
    out = export({"clashes": clashes, "output_path": str(tmp_path / "a.bcfzip")})
    files = _read(out["output_path"])
    said = {i: ET.fromstring(files[f"{g}/markup.bcf"]).findtext("Topic/Priority") for i, g in out["topic_guids"].items()}
    assert said == {"a": None, "b": "low", "c": None} and out["without_priority"] == ["a", "c"]


def test_an_id_cannot_write_outside_its_folder(tmp_path):
    out = export({"clashes": [{"id": "../../evil", "title": "x", "intersection_center": [1, 2, 3]}], "output_path": str(tmp_path / "a.bcfzip")})
    assert all(".." not in name for name in _read(out["output_path"]))


GOOD = {"id": "c1", "element_a": "a", "element_b": "b", "intersection_center": [1, 2, 3]}


@pytest.mark.parametrize("given,said", [
    (None, "output_path required"), ({}, "output_path required"), (12345, "must be an object"), ("  ", "must be an object"), ([], "must be an object"),
    ({"clashes": [GOOD], "output_path": "  "}, "output_path required"), ({"clashes": [GOOD], "output_path": 5}, "output_path required"),
    ({"output_path": "OUT"}, "clashes is missing"), ({"clashes": [], "output_path": "OUT"}, "empty list"), ({"clashes": 9, "output_path": "OUT"}, "must be a list"),
    ({"clashes": [3], "output_path": "OUT"}, "number 1 is not an object"), ({"clashes": [GOOD, {}], "output_path": "OUT"}, "number 2 has neither an id"),
    ({"clashes": [{**GOOD, "intersection_center": None}], "output_path": "OUT"}, "needs intersection_center"),
    ({"clashes": [{**GOOD, "intersection_center": [1, 2]}], "output_path": "OUT"}, "needs intersection_center"),
    ({"clashes": [{**GOOD, "intersection_center": [1, 2, "3"]}], "output_path": "OUT"}, "needs intersection_center"),
    ({"clashes": [GOOD, GOOD], "output_path": "OUT"}, "id of another clash"), ({"clashes": [{**GOOD, "snapshot_png": b"no"}], "output_path": "OUT"}, "not a PNG"),
    ({"clashes": [GOOD], "output_path": "OUT", "action": "delete"}, "Unknown action"), ({"clashes": [GOOD], "output_path": "OUT", "author": 4}, "must be a name"),
])
def test_a_file_is_not_written_for_nothing_or_for_a_broken_clash(tmp_path, given, said):
    target = tmp_path / "out.bcfzip"
    if isinstance(given, dict) and given.get("output_path") == "OUT":
        given = {**given, "output_path": str(target)}
    out = export(given)
    assert out["status"] == "error" and said in out["error"] and not target.exists()


def test_a_folder_is_not_taken_for_a_file(tmp_path):
    assert "is a folder" in export({"clashes": [GOOD], "output_path": str(tmp_path)})["error"]


# ---------- found by a second pair of eyes ----------
@pytest.mark.parametrize("title,read", [("Beam\x00 in wall", "Beam  in wall"), ("Duct\x0b", "Duct "), ("تعارض <&>", "تعارض <&>")])
def test_a_title_that_xml_cannot_hold_does_not_spoil_the_file(tmp_path, title, read):
    """One control character in a name, and no program could open the file that was called written."""
    out = export({"clashes": [{"id": "1", "title": title, "intersection_center": [1, 2, 3]}], "output_path": str(tmp_path / "a.bcfzip")})
    assert out["status"] == "ok"
    with zipfile.ZipFile(tmp_path / "a.bcfzip") as file:
        markup = next(n for n in file.namelist() if n.endswith("markup.bcf"))
        assert ET.fromstring(file.read(markup)).findtext("Topic/Title") == read


def test_two_elements_of_one_id_and_a_box_without_end_are_not_compared():
    same = detect({"elements": [{**COLUMN, "id": 1}, {**WALL, "id": "1"}]})
    assert same["status"] == "error" and "id of another element" in same["error"]
    endless = detect({"elements": [box("a", "IfcColumn", [-1e308] * 3, [1e308] * 3, "structural"), WALL, COLUMN]})
    assert endless["skipped"] == ["a"] and [c["intersection_volume"] for c in endless["clashes"]] == [pytest.approx(0.12)]
