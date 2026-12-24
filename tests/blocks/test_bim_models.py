"""bim_extractor, bim and the container's clash check, on models made here (each figure worked out beside it) and the two samples."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.blocks.as_the_program import by_the_program
from app.blocks.bim import BIMBlock
from app.blocks.bim_extractor import BIMExtractorBlock
from app.blocks.drawing_qto import DrawingQTOBlock
from app.containers.construction import ConstructionContainer

ifcopenshell = pytest.importorskip("ifcopenshell")
pytest.importorskip("ifcopenshell.geom")
api = pytest.importorskip("ifcopenshell.api")

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"
OFFICE, OFFICE_2X3 = FIXTURES / "sample_office.ifc", FIXTURES / "sample_office_2x3.ifc"


def extract(path, **params):
    out = asyncio.run(BIMExtractorBlock().process({"file_path": Path(path)}, params))
    json.dumps(out)
    return out


def bim(action, **data):
    block = BIMBlock()
    block.wire("drawing_qto", DrawingQTOBlock())
    out = asyncio.run(block.process(by_the_program(data), {"action": action}))
    json.dumps(out)
    return out


def container():
    made = ConstructionContainer()
    made.wire("bim_extractor", BIMExtractorBlock())
    return made


class Model:
    """A small model in metres: boxes with a name, a place and a size."""

    def __init__(self, schema="IFC4"):
        self.file = api.run("project.create_file", version=schema)
        self.project = api.run("root.create_entity", self.file, ifc_class="IfcProject", name="Made here")
        api.run("unit.assign_unit", self.file, units=[api.run("unit.add_si_unit", self.file, unit_type=k) for k in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT")])
        whole = api.run("context.add_context", self.file, context_type="Model")
        self.body = api.run("context.add_context", self.file, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=whole)
        self.floors = {}

    def floor(self, name):
        if name not in self.floors:
            self.floors[name] = api.run("root.create_entity", self.file, ifc_class="IfcBuildingStorey", name=name)
            api.run("aggregate.assign_object", self.file, products=[self.floors[name]], relating_object=self.project)
        return self.floors[name]

    def box(self, kind, name, at, size, floor="L1", quantities=None):
        import numpy as np

        element = api.run("root.create_entity", self.file, ifc_class=kind, name=name)
        profile = self.file.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=float(size[0]), YDim=float(size[1]))
        shape = api.run("geometry.add_profile_representation", self.file, context=self.body, profile=profile, depth=float(size[2]))
        api.run("geometry.assign_representation", self.file, product=element, representation=shape)
        place = np.eye(4)
        place[:3, 3] = at
        api.run("geometry.edit_object_placement", self.file, product=element, matrix=place)
        if kind != "IfcOpeningElement":
            api.run("spatial.assign_container", self.file, products=[element], relating_structure=self.floor(floor))
        if quantities:
            held = api.run("pset.add_qto", self.file, product=element, name="Qto_BaseQuantities")
            api.run("pset.edit_qto", self.file, qto=held, properties=quantities)
        return element

    def save(self, path):
        self.file.write(str(path))
        return path


@pytest.fixture()
def crossing(tmp_path):
    """A beam 2 x 0.3 x 0.3 through a column 0.4 x 0.4 x 3: they share 0.4 x 0.3 x 0.3, so the least overlap is 300 mm.
    A door stands in its own wall. A second wall is 50 m away."""
    m = Model()
    m.box("IfcColumn", "COL", (0, 0, 0), (0.4, 0.4, 3), quantities={"NetVolume": 0.48})
    m.box("IfcBeam", "BEAM", (0, 0, 1), (2, 0.3, 0.3), quantities={"NetVolume": 0.18, "Length": 2.0})
    wall = m.box("IfcWall", "WALL", (20, 0, 0), (5, 0.2, 3), floor="L2", quantities={"NetVolume": 2.58, "NetSideArea": 12.9})
    m.box("IfcWall", "FAR", (50, 50, 0), (5, 0.2, 3), floor="L2", quantities={"NetVolume": 3.0, "NetSideArea": 15.0})
    hole = m.box("IfcOpeningElement", "HOLE", (20, 0, 0), (1, 0.2, 2.1))
    api.run("feature.add_feature", m.file, feature=hole, element=wall)
    door = m.box("IfcDoor", "DOOR", (20, 0, 0), (1, 0.2, 2.1), floor="L2")
    api.run("feature.add_filling", m.file, opening=hole, element=door)
    m.box("IfcCovering", "TILES", (90, 0, 0), (1, 1, 0.01))
    return m.save(tmp_path / "crossing.ifc")


# ---------- what a model holds ----------
@pytest.mark.parametrize("path,schema,count,counts", [
    (OFFICE, "IFC4", 27, {"walls": 8, "slabs": 2, "beams": 2, "columns": 4, "doors": 2, "windows": 2, "pipes": 1, "ducts": 1, "lighting": 1, "spaces": 2, "storeys": 2}),
    (OFFICE_2X3, "IFC2X3", 24, {"walls": 8, "slabs": 2, "beams": 2, "columns": 4, "doors": 2, "windows": 2, "spaces": 2, "storeys": 2}),
])
def test_each_element_counts_once_in_both_schemas(path, schema, count, counts):
    out = extract(path)
    assert out["status"] == "success" and out["ifc_schema"] == schema and out["element_count"] == count
    assert {c: q["count"] for c, q in out["quantities"].items()} == counts
    assert len({e["id"] for e in out["building_elements"]}) == count and out["truncated"] is False


def test_quantities_are_the_models_own_with_their_unit(crossing):
    out = extract(crossing)
    assert out["units"] == {"length": "metre", "area": "square metre", "volume": "cubic metre"}
    assert out["quantities"]["walls"]["totals"] == {
        "netvolume": {"total": 5.58, "unit": "cubic metre", "elements": 2}, "netsidearea": {"total": 27.9, "unit": "square metre", "elements": 2}}
    assert out["quantities"]["beams"]["totals"]["length"] == {"total": 2.0, "unit": "metre", "elements": 1}
    assert out["quantities"]["doors"]["totals"] == {}
    # a covering has no category here: it is named, and an opening is no element that is built
    assert out["other_elements"] == {"IfcCovering": 1}


def test_a_limit_is_told_and_the_counts_stay_whole():
    out = extract(OFFICE, max_elements=5)
    assert out["element_count"] == 27 and len(out["building_elements"]) == 5 and out["elements_not_read"] == 22 and out["truncated"] is True
    assert out["quantities"]["walls"]["count"] == 8 and out["quantities"]["walls"]["items_returned"] == 5


def test_a_type_or_a_place_narrows_the_elements(crossing):
    assert [e["name"] for e in extract(crossing, element_types=["IfcWall"])["building_elements"]] == ["WALL", "FAR"]
    assert {e["name"] for e in extract(crossing, location="l2", run_clash_detection=False)["building_elements"]} == {"WALL", "FAR", "DOOR"}
    assert "It has L1, L2" in extract(crossing, location="Roof")["error"]
    assert "not a type of IFC4" in extract(crossing, element_types=["IfcWalls"])["error"]


def test_a_model_without_a_building_element_is_no_success(tmp_path):
    """One storey and nothing on it was answered as a model of one element."""
    empty = Model()
    empty.floor("L1")
    out = extract(empty.save(tmp_path / "empty.ifc"))
    assert out["status"] == "error" and out["error"] == "The model holds no building element: only 1 storey." and "element_count" not in out
    rooms = Model()
    for n in range(2):
        api.run("aggregate.assign_object", rooms.file, products=[api.run("root.create_entity", rooms.file, ifc_class="IfcSpace", name=f"R{n}")], relating_object=rooms.floor("L1"))
    out = extract(rooms.save(tmp_path / "rooms.ifc"))
    assert out["status"] == "success" and (out["element_count"], out["building_element_count"]) == (3, 0)
    assert out["notes"] == ["The model holds no building element: only 2 spaces and 1 storey."] and out["clash_report"]["status"] == "not checked"


def test_none_of_a_type_is_an_answer_and_not_a_model_without_elements(crossing):
    """A model with walls and no roof was answered with "The model holds no element"."""
    out = extract(crossing, element_types=["IfcRoof"])
    assert out["status"] == "success" and out["element_count"] == 0 and out["notes"] == ["No element of the model is of IfcRoof."]
    assert bim("get_elements", file_path=crossing, element_type="IfcRoof")["count"] == 0
    whole, floor = extract(crossing), extract(crossing, location="L2")
    # column, beam, two walls, door and tiles; the tiles have no category and stand on L1
    assert (whole["building_element_count"], floor["building_element_count"]) == (6, 3) and floor["other_elements"] == {} and whole["notes"] == []


# ---------- clashes ----------
@pytest.mark.parametrize("tolerance,found", [(10, 1), (299, 1), (301, 0)])
def test_a_beam_through_a_column_is_found_and_a_door_in_its_wall_is_not(crossing, tolerance, found):
    report = extract(crossing, clash_tolerance_mm=tolerance)["clash_report"]
    assert report["status"] == "checked" and report["clash_count"] == found == len(report["clashes"])
    if found:
        hit = report["clashes"][0]
        assert {hit["name_a"], hit["name_b"]} == {"BEAM", "COL"} and hit["overlap_mm"] == pytest.approx(300, abs=0.5)


def test_the_pipe_through_the_wall_of_the_sample_is_the_only_clash():
    report = extract(OFFICE)["clash_report"]
    assert [({c["name_a"], c["name_b"]}, c["overlap_mm"]) for c in report["clashes"]] == [({"Pipe-Storm-001", "Wall-GF-E"}, pytest.approx(200, abs=1))]
    assert "not geometric intersection" in report["detection_method_disclaimer"]


def test_two_elements_of_one_name_are_no_clash(tmp_path):
    m = Model()
    for x in (0, 30):
        m.box("IfcBeam", "B1", (x, 0, 0), (2, 0.3, 0.3))
    report = extract(m.save(tmp_path / "names.ifc"))["clash_report"]
    assert report["clash_count"] == 0 and report["detection_method"] == "aabb_intersection"


def test_a_model_that_could_not_be_compared_is_not_called_free_of_clashes(tmp_path, monkeypatch):
    m = Model()
    for name in ("A", "B"):
        api.run("root.create_entity", m.file, ifc_class="IfcWall", name=name)
    path = m.save(tmp_path / "shapeless.ifc")
    report = extract(path)["clash_report"]
    assert report["status"] == "not checked" and "nothing could be compared" in report["reason"] and "clash_count" not in report
    out = asyncio.run(container().bim_clash_detection({"file_path": str(path)}, {}))
    assert out["status"] == "error" and "not checked for clashes" in out["error"]


def test_the_container_reports_the_clash_with_both_sides(crossing):
    out = asyncio.run(container().bim_clash_detection({"file_path": str(crossing)}, {}))
    assert out["clash_summary"]["total_clashes"] == 1 and out["clash_summary"]["detection_method"] == "aabb_intersection"
    clash = out["clashes"][0]
    assert clash["involved_disciplines"] == ["beams", "columns"] and "BEAM" in clash["description"] and "300.0 mm" in clash["description"]
    again = asyncio.run(container().bim_clash_detection({"file_path": str(crossing)}, {}))
    assert again["clashes"][0]["clash_id"] == clash["clash_id"]
    rows = asyncio.run(container()._query_bim_location(str(crossing), "L1"))
    assert {r["name"] for r in rows} == {"COL", "BEAM"}


# ---------- the bim block ----------
def test_bim_parses_all_types_or_the_ones_asked_for(crossing):
    out = bim("parse_ifc", file_path=OFFICE)
    assert out["count"] == 27 and out["count_by_category"]["columns"] == 4 and out["project"]["name"] == "Sample Building"
    out = bim("parse_ifc", file_path=OFFICE, element_types=["IfcDoor", "IfcSlab"])
    assert out["count"] == 4 and {e["ifc_type"] for e in out["elements"]} == {"IfcDoor", "IfcSlab"}
    thick = bim("get_elements", file_path=crossing, element_type="IfcWall", properties={"Qto_BaseQuantities.NetVolume": 3.0})
    assert thick["count"] == 2 and thick["count_with_properties"] == 1 and thick["elements"][0]["name"] == "FAR"


def test_bim_finds_what_stands_in_a_box(crossing):
    out = bim("spatial_query", file_path=crossing, bbox=[-1, -1, 2, 1, 1, 4])
    assert out["match_count"] == 1 and list(out["matches_by_type"]) == ["IfcColumn"]          # the beam ends at 1.3 m
    out = bim("spatial_query", file_path=crossing, bbox=[17, -1, 0, 23, 1, 3], element_types=["IfcWall", "IfcDoor"])
    assert {t: v["count"] for t, v in out["matches_by_type"].items()} == {"IfcWall": 1, "IfcDoor": 1} and out["unit"] == "metre"
    assert bim("spatial_query", file_path=crossing, bbox=[500, 500, 0, 501, 501, 1])["match_count"] == 0


def test_bim_compares_every_type_and_names_what_came_and_went(crossing, tmp_path):
    later = ifcopenshell.open(str(crossing))
    gone = next(e for e in later.by_type("IfcBeam"))
    gone_id = gone.GlobalId
    api.run("root.remove_product", later, product=gone)
    later.by_type("IfcColumn")[0].Name = "COL-2"
    new = [api.run("root.create_entity", later, ifc_class="IfcSlab", name=n).GlobalId for n in ("S1", "S2")]
    later.write(str(tmp_path / "later.ifc"))
    out = bim("compare_versions", old_version=crossing, new_version=tmp_path / "later.ifc")
    # elements: column, beam, two walls, door, tiles and two storeys, 8; one goes and two come, 9
    assert (out["old_count"], out["new_count"], out["difference"], out["change_percent"]) == (8, 9, 1, 12.5)
    assert [e["id"] for e in out["removed"]] == [gone_id] and {e["id"] for e in out["added"]} == set(new)
    assert out["by_type"]["IfcSlab"] == {"old": 0, "new": 2, "difference": 2} and out["by_type"]["IfcWall"]["difference"] == 0
    assert [(c["old"]["name"], c["new"]["name"]) for c in out["renamed_or_retyped"]] == [("COL", "COL-2")] and out["unchanged_count"] == 6
    same = bim("compare_versions", old_version=OFFICE, new_version=OFFICE)
    assert same["unchanged_count"] == 27 and same["added"] == same["removed"] == []
    assert "no id in common" in " ".join(bim("compare_versions", old_version=OFFICE, new_version=OFFICE_2X3)["notes"])


def test_bim_indexes_a_folder_and_names_what_it_could_not_read(tmp_path):
    shutil.copy(OFFICE, tmp_path / "a.ifc")
    for name, body in (("b.ifc", b"broken"), ("c.dwg", b"x"), ("d.txt", b"x"), ("e.xlsx", b"x")):
        (tmp_path / name).write_bytes(body)
    out = bim("index_folder", folder_path=tmp_path, project_id="p1")
    assert out["indexed"] == 3 and out["by_type"] == {"bim_model": 2, "schedule": 1} and out["not_read"] == ["b.ifc"]
    assert out["files"][0]["total_elements"] == 23 and [n["name"] for n in out["not_supported"]] == ["c.dwg"]
    (tmp_path / "empty").mkdir()
    assert "holds no file" in bim("index_folder", folder_path=tmp_path / "empty")["error"]


def test_bim_gives_a_pdf_drawing_to_the_drawings_block():
    out = bim("process_pdf", file_path=FIXTURES / "synthetic_tm_detail.pdf")
    assert out["status"] == "success" and out["drawing"]["drawing_number"].startswith("PK-INF") and out["drawing"]["title_candidates"][0] == "TRAFFIC MANAGEMENT DETAIL"


# ---------- refusals ----------
@pytest.mark.parametrize("given,said", [
    (None, "No file_path"), ({}, "No file_path"), ("  ", "No file_path"), ({"file_path": ""}, "No file_path"), (12345, "not 12345"), ([], "not []"),
    ({"file_path": 9}, "not 9"), ({"file_path": "gone.ifc"}, "not found"), ({"file_path": "tower.RVT"}, "In Revit use"), ({"file_path": "tower.nwd"}, "In Navisworks"),
    ({"file_path": __file__}, "must be an .ifc"), ({"bytes": b"no model"}, "could not be read"),
])
def test_the_extractor_never_answers_without_a_model(given, said):
    out = asyncio.run(BIMExtractorBlock().process(by_the_program(given)))
    assert out["status"] == "error" and said in out["error"] and "building_elements" not in out


def test_a_model_given_as_bytes_is_read_and_leaves_no_file_behind(monkeypatch, tmp_path):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    out = asyncio.run(BIMExtractorBlock().process({"bytes": OFFICE.read_bytes()}, {"run_clash_detection": False}))
    assert out["element_count"] == 27 and out["clash_report"] == {} and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("params,said", [
    ({"clash_tolerance_mm": -1}, "0 or more"), ({"clash_tolerance_mm": "10"}, "must be a number"), ({"max_elements": 0}, "1 or more"),
    ({"run_clash_detection": "yes"}, "true or false"), ({"element_types": []}, "must be a list"), ({"element_types": "IfcWall"}, "must be a list"), ({"location": 4}, "must be the name"),
])
def test_the_extractor_refuses_a_wrong_setting(params, said):
    out = extract(OFFICE, **params)
    assert out["status"] == "error" and said in out["error"]


@pytest.mark.parametrize("action,data,said", [
    ("parse_ifc", {}, "No file_path"), ("parse_ifc", {"file_path": "x.dwg"}, "DWG is not supported"), ("parse_ifc", {"file_path": OFFICE, "element_types": []}, "empty list"),
    ("get_elements", {"file_path": OFFICE}, "must be an IFC type"), ("get_elements", {"file_path": OFFICE, "element_type": "IfcWall", "properties": ["x"]}, "must name the values"),
    ("spatial_query", {"file_path": OFFICE}, "six numbers"), ("spatial_query", {"file_path": OFFICE, "bbox": [0, 0, 0, 1, 1]}, "six numbers"),
    ("spatial_query", {"file_path": OFFICE, "bbox": [0, 0, 0, 1, 1, "a"]}, "must be a number"), ("spatial_query", {"file_path": OFFICE, "bbox": [2, 0, 0, 1, 1, 1]}, "more than its maximum"),
    ("spatial_query", {"bbox": [0, 0, 0, 1, 1, 1]}, "No file_path"), ("compare_versions", {"old_version": OFFICE}, "are needed"),
    ("compare_versions", {"old_version": OFFICE, "new_version": "gone.ifc"}, "new_version: File not found"), ("index_folder", {}, "path of a folder"),
    ("process_pdf", {"file_path": OFFICE}, "reads a .pdf"), ("process_pdf", {}, "No file_path"), ("extract_dwg_metadata", {"file_path": "a.dwg"}, "DWG is not supported"),
    ("dance", {}, "Unknown action"), (None, {}, "Unknown action"), (7, {}, "Unknown action"),
])
def test_bim_refuses_in_plain_words(action, data, said):
    out = bim(action, **data)
    assert out["status"] == "error" and said in out["error"]


@pytest.mark.parametrize("given", [5, [], True, 3.5])
def test_bim_refuses_what_is_no_object(given):
    out = asyncio.run(BIMBlock().process(by_the_program(given), {"action": "parse_ifc"}))
    assert out["status"] == "error" and "must be a model's path" in out["error"]


# ---------- found by a second pair of eyes ----------
def test_a_model_cut_short_is_refused_not_counted_in_part(tmp_path):
    """Half of the model was answered as a model of 13 elements, and a comparison called the lost ones removed."""
    whole = (FIXTURES / "sample_office.ifc").read_bytes()
    assert extract(FIXTURES / "sample_office.ifc", run_clash_detection=False)["element_count"] == 27
    half = tmp_path / "half.ifc"
    for part in (0.3, 0.5, 0.95):
        half.write_bytes(whole[: int(len(whole) * part)])
        out = extract(half, run_clash_detection=False)
        assert out["status"] == "error" and "cut short" in out["error"], part
    compared = bim("compare_versions", old_version=str(FIXTURES / "sample_office.ifc"), new_version=str(half))
    assert compared["status"] == "error" and compared["error"].startswith("new_version: The model is cut short")


#: Reads every damaged copy of a model in one process of its own, and says how each was answered.
_READ_THEM_ALL = """
import random, sys
from pathlib import Path
from block_registry.bim.ifcmodels import answer
from block_registry.bim_extractor.ifcread import extract
whole, place, said = Path(sys.argv[1]).read_bytes(), Path(sys.argv[2]), []
pick = random.Random(9)
start, end = whole.index(b"DATA;") + 5, whole.rindex(b"ENDSEC")
for n in range(120):
    if n % 3 == 0:
        damaged = whole[:pick.randrange(1, len(whole) - 20)]
    elif n % 3 == 1:
        damaged = bytearray(whole)
        for _ in range(pick.choice((1, 3, 20))):
            damaged[pick.randrange(start, end)] = pick.choice(b"#,;()'$*0123456789ABC\\n ")
    else:
        at = pick.randrange(start, end)
        damaged = whole[:at] + whole[min(end, at + pick.randint(1, 400)):]
    path = place / f"m{n}.ifc"
    path.write_bytes(bytes(damaged))
    out = extract(str(path))
    said.append(out["status"])
    if n % 3 == 0:
        assert out["status"] == "error", (n, out)
listed = answer("index_folder", {"folder_path": str(place)})
assert listed["indexed"] == 120 and len(listed["not_read"]) >= 40, listed["not_read"]
assert set(said) <= {"success", "error"}
print("read", len(said))
"""


def test_a_damaged_model_never_ends_the_process(tmp_path):
    """The library is not in Python: on a model cut short, or damaged inside, some of its versions end the whole process, and
    with it a server and all who are on it. So this reads them in a process of its own and asks whether that one lived."""
    done = subprocess.run([sys.executable, "-c", _READ_THEM_ALL, str(OFFICE), str(tmp_path)], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, f"ended with {done.returncode}: {done.stderr[-2000:]}"
    assert done.stdout.strip().endswith("read 120")


@pytest.mark.parametrize("content,said", [(b"", "does not begin as one"), (b"hello", "does not begin as one"), (b"ISO-10303-21;\n", "cut short")])
def test_a_file_that_is_no_whole_model_is_refused_before_the_library_opens_it(tmp_path, monkeypatch, content, said):
    import ifcopenshell

    monkeypatch.setattr(ifcopenshell, "open", lambda *_: pytest.fail("the library was given a file that is not whole"))
    path = tmp_path / "x.ifc"
    path.write_bytes(content)
    assert said in extract(str(path))["error"]


def _changed(tmp_path, change):
    """A copy of the sample office with one change in its text, and the model as the library reads it, to find numbers in."""
    path = tmp_path / "changed.ifc"
    whole = OFFICE.read_bytes().replace(b"\r\n", b"\n")
    damaged = change(whole, ifcopenshell.open(str(OFFICE)))
    assert damaged != whole
    path.write_bytes(damaged)
    return path


def _one(model, kind, at=0):
    return model.by_type(kind)[at]


def _instead(whole, entity, old, new):
    """The line of one entity with ``old`` changed to ``new``, once."""
    begin = whole.index(b"\n#%d=" % entity.id()) + 1
    end = whole.index(b"\n", begin)
    line = whole[begin:end]
    assert old in line, line
    return whole[:begin] + line.replace(old, new, 1) + whole[end:]


def _ref(entity):
    return b"#%d" % entity.id()


def _placement_on_itself(whole, model):
    place = _one(model, "IfcWall").ObjectPlacement
    return _instead(whole, place, b"PLACEMENT($", b"PLACEMENT(" + _ref(place))


def _two_placements_in_a_circle(whole, model):
    one, other = (_one(model, "IfcWall", n).ObjectPlacement for n in (0, 1))
    return _instead(_instead(whole, one, b"PLACEMENT($", b"PLACEMENT(" + _ref(other)), other, b"PLACEMENT($", b"PLACEMENT(" + _ref(one))


def _a_wall_in_the_wall_it_holds(whole, model):
    a, b = (_ref(_one(model, "IfcWall", n)) for n in (0, 1))
    more = b"#9001=IFCRELAGGREGATES('0000000000000000000001',$,$,$,%s,(%s));\n#9002=IFCRELAGGREGATES('0000000000000000000002',$,$,$,%s,(%s));\n"
    return whole.replace(b"ENDSEC;\nEND-ISO", more % (a, b, b, a) + b"ENDSEC;\nEND-ISO")


def _a_wall_in_itself(whole, model):
    wall = _ref(_one(model, "IfcWall"))
    return whole.replace(b"ENDSEC;\nEND-ISO", b"#9001=IFCRELAGGREGATES('0000000000000000000001',$,$,$,%s,(%s));\nENDSEC;\nEND-ISO" % (wall, wall))


def _ten_thousand_placements(whole, model):
    at = _ref(_one(model, "IfcAxis2Placement3D"))
    more = b"".join(b"#%d=IFCLOCALPLACEMENT(%s,%s);\n" % (9001 + n, b"#%d" % (9000 + n) if n else b"$", at) for n in range(10_000))
    place = _one(model, "IfcWall").ObjectPlacement
    return _instead(whole, place, b"PLACEMENT($", b"PLACEMENT(#19000").replace(b"ENDSEC;\nEND-ISO", more + b"ENDSEC;\nEND-ISO")


@pytest.mark.parametrize("change,said", [
    (_placement_on_itself, "stands on itself"), (_two_placements_in_a_circle, "stands on itself"), (_a_wall_in_the_wall_it_holds, "a part of itself"),
    (_a_wall_in_itself, "a part of itself"), (_ten_thousand_placements, "stand one on another"),
])
def test_what_stands_on_itself_is_refused_and_ends_no_process(tmp_path, change, said):
    """The library follows such a circle until the process ends, or for ever: so each is asked in a process of its own."""
    path = _changed(tmp_path, change)
    ask = ("import sys\nfrom block_registry.bim.ifcmodels import answer\nfrom block_registry.bim_extractor.ifcread import extract\n"
           "one = extract(sys.argv[1])\ntwo = answer('spatial_query', {'file_path': sys.argv[1], 'bbox': [0, 0, 0, 5, 5, 3]})\n"
           "print(one['status'], two['status'], one['error'] == two['error'], one['error'])")
    done = subprocess.run([sys.executable, "-c", ask, str(path)], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0 and done.stdout.startswith("error error True The model is damaged") and said in done.stdout, (done.returncode, done.stdout, done.stderr[-500:])


def _without_a_line(whole, model):
    wall = _one(model, "IfcWall")
    begin = whole.index(b"\n#%d=" % wall.id())
    return whole[:begin] + whole[whole.index(b"\n", begin + 1):]


def _twice(whole, model):
    wall = _one(model, "IfcWall")
    begin = whole.index(b"\n#%d=" % wall.id())
    line = whole[begin:whole.index(b"\n", begin + 1)]
    return whole.replace(line, line + line)


@pytest.mark.parametrize("change,said", [
    (lambda whole, _: whole[:9000] + b"\0" * 200 + whole[9200:], "byte 9001"),  # a failed copy; the end is there
    (lambda whole, _: whole[:9000] + bytes(range(128, 188)) + whole[9060:], "damaged"),
    (lambda whole, _: whole[:9000] + whole[9200:], "damaged"),
    (lambda whole, _: whole[: len(whole) // 2] + b"\nEND-ISO-10303-21;\n", "cut short"),
    (lambda whole, _: whole + whole, "a second file"),
    (_without_a_line, "which is not there"), (_twice, "is there twice"),
    (lambda whole, model: _instead(whole, _one(model, "IfcWall"), b"=IFCWALL", b"=IFCWALK"), "IFCWALK, which its schema does not have"),
    (lambda whole, model: _instead(whole, _one(model, "IfcRelContainedInSpatialStructure"), _ref(_one(model, "IfcRelContainedInSpatialStructure").RelatingStructure), b"#8"), "IFCSIUNIT as its RelatingStructure"),
    (lambda whole, model: _instead(whole, _one(model, "IfcWall"), b",$", b""), "values where its schema has"),
    (lambda whole, _: whole.replace(b".LENGTHUNIT.", b".LENGTHUNIX."), ".LENGTHUNIX. as its UnitType"),
    (lambda whole, _: whole.replace(b"IFCDIRECTION((0.,0.,1.))", b"IFCDIRECTION((0.,'x',1.))"), "a text as its DirectionRatios"),
    (lambda whole, _: whole.replace(b"IFCDIRECTION((0.,0.,1.))", b"IFCDIRECTION(0.)"), "a figure as its DirectionRatios"),
])
def test_a_damaged_model_with_its_end_is_refused_not_counted_in_part(tmp_path, change, said):
    """200 bytes that a copy left empty took a wall and its volume out of the figures, and nothing said so."""
    path = _changed(tmp_path, change)
    out = extract(path, run_clash_detection=False)
    assert out["status"] == "error" and said in out["error"], out.get("error", out)
    for asked in (bim("parse_ifc", file_path=str(path)), bim("compare_versions", old_version=str(OFFICE), new_version=str(path)),
                  bim("spatial_query", file_path=str(path), bbox=[0, 0, 0, 1, 1, 1])):
        assert asked["status"] == "error" and said in asked["error"]


def test_what_many_programs_write_is_no_damage(tmp_path):
    """A comment, a text with a quote in it or over two lines, letters of another alphabet, another order, and lines of any width."""
    whole = OFFICE.read_bytes().replace(b"\r\n", b"\n")
    head, rest = whole.split(b"DATA;\n", 1)
    lines, end = rest.split(b"ENDSEC;", 1)
    turned = b"\n".join(reversed(lines.strip().split(b"\n")))
    said = "'It''s /* no comment */ #1 = ('';''),\nSchlüssel 門'''".encode()
    turned = turned.replace(b"'Sample Building'", said).replace(b",", b" ,\r\n ", 40).replace(b"=IFC", b"= IFC")
    path = tmp_path / "other.ifc"
    path.write_bytes(head.replace(b"FILE_NAME(", b"FILE_NAME( /* the file's name; */ ") + b"DATA;\n/* it's all; */\n" + turned + b"\nENDSEC;" + end + b"\n\n")
    want, got = extract(OFFICE), extract(path)
    assert got["status"] == "success", got
    assert got["project_info"]["name"].startswith("It's /* no comment */ #1 = (';'),")
    for name in ("element_count", "other_elements", "units"):
        assert got[name] == want[name]
    assert {c: q["totals"] for c, q in got["quantities"].items()} == {c: q["totals"] for c, q in want["quantities"].items()}


def test_an_entity_lost_whole_that_no_other_names_leaves_its_number(tmp_path):
    def without_a_relation(whole, model):
        begin = whole.index(b"\n#%d=" % _one(model, "IfcRelContainedInSpatialStructure").id())
        return whole[:begin] + whole[whole.index(b"\n", begin + 1):]

    count = len(list(ifcopenshell.open(str(OFFICE))))
    path = _changed(tmp_path, without_a_relation)
    assert extract(OFFICE)["file_numbering"] == {"entities": count, "first_number": 1, "last_number": count, "numbers_not_there": 0}
    for out in (extract(path), bim("parse_ifc", file_path=str(path)), bim("spatial_query", file_path=str(path), bbox=[0, 0, 0, 1, 1, 1])):
        assert (out["status"], out["file_numbering"]["entities"], out["file_numbering"]["numbers_not_there"]) == ("success", count - 1, 1)
    both = bim("compare_versions", old_version=str(OFFICE), new_version=str(path))["file_numbering"]
    assert [both[side]["numbers_not_there"] for side in ("old_version", "new_version")] == [0, 1]
