"""The clash loader judges whole models only: what a cut file has lost would read as free of clashes."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("ifcopenshell")
pytest.importorskip("ifcopenshell.geom")
pytest.importorskip("trimesh")

from app.blocks.ifc_loader import IncompleteModel, load_elements

ROOT = Path(__file__).resolve().parents[2]
OFFICE = ROOT / "tests" / "fixtures" / "sample_office.ifc"


def test_a_whole_model_gives_its_elements():
    found = list(load_elements(OFFICE))
    assert len(found) == 19 and all(e.bbox for e in found)


@pytest.mark.parametrize("part", [0.1, 0.5, 0.65, 0.99])
def test_a_model_cut_short_is_refused_and_not_read_in_part(tmp_path, monkeypatch, part):
    """Cut at 14,000 of 21,751 bytes it gave 14 of the 19 elements with no word of the other five; cut elsewhere, version
    0.8.5 of the library ended the process. So the library must not be given the file at all."""
    import ifcopenshell

    monkeypatch.setattr(ifcopenshell, "open", lambda *_: pytest.fail("the library was given a file that is not whole"))
    whole = OFFICE.read_bytes()
    cut = tmp_path / "cut.ifc"
    cut.write_bytes(whole[: int(len(whole) * part)])
    with pytest.raises(IncompleteModel, match="cut short"):
        list(load_elements(cut))


@pytest.mark.parametrize("content", [b"", b"hello"])
def test_what_is_no_model_is_refused(tmp_path, content):
    path = tmp_path / "x.ifc"
    path.write_bytes(content)
    with pytest.raises(IncompleteModel, match="does not begin as one"):
        list(load_elements(path))


def test_the_kit_carries_the_same_loader():
    kit = ROOT / "block_store" / "kits" / "mep_coordination" / "bundle" / "app" / "blocks" / "ifc_loader.py"
    assert kit.read_bytes() == (ROOT / "app" / "blocks" / "ifc_loader.py").read_bytes()
