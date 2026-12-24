"""bim, bim_extractor, vdc_clash_detection and vdc_bcf_export as a product gets them: their folders and nothing of the Store.

Copied out with the files of their cards they stopped at "No module named 'app'"."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "block_registry"
OFFICE = ROOT / "tests" / "fixtures" / "sample_office.ifc"
SHEET = ROOT / "tests" / "fixtures" / "synthetic_tm_detail.pdf"
BLOCKS = ("bim", "bim_extractor", "vdc_clash_detection", "vdc_bcf_export")
WALL, DUCT = {"id": "w", "element_type": "IfcWall", "min": [0, 0, 0], "max": [5, 0.2, 3]}, {"id": "d", "element_type": "IfcDuctSegment", "min": [1, 0.1, 1], "max": [2, 1, 2]}
CLASH = {"id": "w|d", "title": "Duct in wall", "intersection_center": [1.5, 0.15, 1.5]}

_USE = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location('a_block', sys.argv[1]); block = importlib.util.module_from_spec(spec); spec.loader.exec_module(block)
out = [block.run(**call) for call in json.loads(sys.argv[2])]
print(json.dumps([out, sorted(m for m in sys.modules if m.split('.')[0] in ('app', 'block_registry'))]))
"""


def _card(name):
    return json.loads((REGISTRY / name / "block.json").read_text(encoding="utf-8"))


def _carry(name, to):
    """The files a card names: its own, its package's and its list of packages."""
    here = to / name
    here.mkdir(parents=True)
    shutil.copytree(REGISTRY / name / _card(name)["package"], here / _card(name)["package"], ignore=shutil.ignore_patterns("__pycache__"))
    for file in ("block.py", "block.json", "requirements.txt"):
        if (REGISTRY / name / file).is_file():
            shutil.copy(REGISTRY / name / file, here / file)


def _use(tmp_path, name, *calls):
    done = subprocess.run([sys.executable, "-c", _USE, str(tmp_path / "vendor" / name / "block.py"), json.dumps(calls)], cwd=tmp_path, capture_output=True, text=True, check=False,
                          env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert done.returncode == 0, done.stderr[-2000:]
    out, store = json.loads(done.stdout.splitlines()[-1])
    assert store == [], "it runs on the Store's code"
    return out


@pytest.mark.parametrize("name,calls,right", [
    ("bim_extractor", [{"file_path": str(OFFICE)}, {"input": {"run_clash_detection": False}, "file_path": str(OFFICE)}, {}], lambda o: [x.get("element_count") for x in o] == [27, 27, None] and "No file_path" in o[2]["error"]),
    ("bim", [{"action": "parse_ifc", "file_path": str(OFFICE)}, {"file_path": str(OFFICE), "action": "get_elements", "element_type": "IfcDoor"}, {"input": 7, "action": "parse_ifc"}], lambda o: (o[0]["count"], o[1]["count"], o[2]["status"]) == (27, 2, "error")),
    ("vdc_clash_detection", [{"elements": [WALL, DUCT]}, {"input": json.dumps({"elements": [WALL, DUCT]})}, {"input": 5}], lambda o: [len(x.get("clashes", [])) for x in o] == [1, 1, 0] and o[2]["status"] == "error"),
    ("vdc_bcf_export", [{"clashes": [CLASH], "output_path": "a.bcfzip", "overwrite": True}, {"input": {"clashes": [CLASH]}, "output_path": "b.bcfzip", "overwrite": True}, {}], lambda o: [x["status"] for x in o] == ["ok", "ok", "error"]),
])
def test_a_block_runs_from_the_files_its_card_names(tmp_path, name, calls, right):
    if name.startswith("bim"):
        pytest.importorskip("ifcopenshell")
    for needed in (name, *_card(name)["requires"]):
        _carry(needed, tmp_path / "vendor")
    for _ in range(2):  # and again after a restart
        out = _use(tmp_path, name, *calls)
        assert right(out), out


def test_bim_reads_a_drawing_beside_the_drawing_block_and_says_what_to_put_there_without_it(tmp_path):
    pytest.importorskip("ifcopenshell")
    pytest.importorskip("fitz")
    for name in ("bim", "bim_extractor"):
        _carry(name, tmp_path / "vendor")
    call = {"action": "process_pdf", "file_path": str(SHEET)}
    out = _use(tmp_path, "bim", call)[0]
    assert out["status"] == "error" and "put that block's folder at" in out["error"] and "drawing_qto" in out["error"]
    _carry("drawing_qto", tmp_path / "vendor")
    assert _use(tmp_path, "bim", call)[0]["drawing"]["scale"] == "1:500"
    shutil.rmtree(tmp_path / "vendor" / "bim_extractor")
    done = subprocess.run([sys.executable, str(tmp_path / "vendor" / "bim" / "block.py")], cwd=tmp_path, capture_output=True, text=True, check=False, env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert done.returncode != 0 and "bim runs on the bim_extractor block's code" in done.stderr


@pytest.mark.parametrize("name", BLOCKS)
def test_the_card_names_the_folder_the_blocks_and_the_packages_it_needs(name):
    card = _card(name)
    folder = REGISTRY / name / card["package"]
    spec = importlib.util.spec_from_file_location(f"{name}_on_its_card", REGISTRY / name / "block.py")
    block = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(block)
    assert callable(block.run) and card["requires"] == (["bim_extractor", "drawing_qto"] if name == "bim" else []) == card["permissions"]["blocks"]
    for file in (REGISTRY / name / "block.py", *folder.glob("*.py")):
        text = file.read_text(encoding="utf-8")
        assert "from app" not in text and "import app" not in text and "import block_registry" not in text, file
    assert f"COPY {card['package']} ./{card['package']}" in (REGISTRY / name / "Dockerfile").read_text(encoding="utf-8")
    needs = (REGISTRY / name / "requirements.txt")
    assert (needs.is_file() and "ifcopenshell" in needs.read_text(encoding="utf-8")) is ("ifcopenshell" in card["permissions"]["imports"])


@pytest.mark.parametrize("name", BLOCKS)
def test_the_store_calls_the_same_code(name):
    from app.blocks import get_block

    made = get_block(name)
    assert made.name == name and made.version == _card(name)["version"]
