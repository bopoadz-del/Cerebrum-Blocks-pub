"""One thing teaches a field: no kit of code stands beside its teaching, and no client is in it.

``leftovers`` is generic over whatever teachings the Store holds, and is itself tried on
made-up trees.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.blocks.teachings import FIELDS, ROOT, taught


def leftovers(root: Path) -> list[str]:
    """What is still there of a field's kit of code: its folder, its block, its card, or a line in the gate file."""
    gate = root / "control_delete_gate.json"
    gated = {b.get("block") for b in json.loads(gate.read_text(encoding="utf-8")).get("blocks", [])} if gate.is_file() else set()
    found = []
    for pack in sorted((root / "block_store" / "packs").glob("teaching_*")):
        field = pack.name[len("teaching_"):]
        if any(p.is_file() and "__pycache__" not in p.parts for p in (root / "app" / "blocks" / field).rglob("*")):
            found.append(f"app/blocks/{field}")  # a folder with only compiled files is git's leftover, not a kit
        for rel in (f"app/blocks/{field}_kit.py", f"app/blocks/{field}_reasoning.py",
                    f"block_registry/{field}_kit", f"block_registry/{field}_reasoning"):
            if (root / rel).exists():
                found.append(rel)
        found += [f"control_delete_gate.json:{field}_{kind}" for kind in ("kit", "reasoning") if f"{field}_{kind}" in gated]
    return found


def test_no_kit_of_code_stands_beside_its_teaching():
    assert len(FIELDS) >= 18
    assert leftovers(ROOT) == []


def test_no_block_is_declared_as_rules_for_the_old_engine():
    assert not list((ROOT / "app" / "blocks").glob("*/invariants.yaml"))
    assert not list((ROOT / "app" / "blocks").glob("*/design_basis.yaml"))


@pytest.mark.parametrize("field", FIELDS)
def test_a_teaching_says_it_holds_no_sites_figures(field):
    """And its worked numbers say that they are made up, so nobody takes one for a real value."""
    manifest = json.loads((ROOT / "block_store" / "packs" / f"teaching_{field}" / "manifest.json").read_text(encoding="utf-8"))
    assert "It holds no site's figures" in manifest["description"]
    for kernel in taught(field)["kernels"]:
        for step in kernel["steps"]:
            if re.match(r"Worked (chain|case|example)", step):
                assert re.search(r"made[ -]up", step), (field, kernel["name"], step[:80])


def test_a_dose_in_a_worked_case_says_it_is_for_nobody():
    for field, names in {"dental": ("dental_anaesthetic_maximum", "dental_dose_working"),
                         "aesthetic": ("aesthetic_neuromodulator_units", "aesthetic_peels_and_numbing")}.items():
        for kernel in taught(field)["kernels"]:
            if kernel["name"] in names:
                worked = [s for s in kernel["steps"] if s.startswith("Worked chain")]
                assert worked and all("no dose for anybody" in s for s in worked), kernel["name"]


# ---- the check on made-up trees -------------------------------------------
def _pack(root: Path, field: str) -> None:
    (root / "block_store" / "packs" / f"teaching_{field}").mkdir(parents=True)


@pytest.mark.parametrize("there, gated, expect", [
    ([], None, []),
    ([], ["kb_kit", "other"], ["control_delete_gate.json:kb_kit"]),
    (["app/blocks/ka_kit.py"], [], ["app/blocks/ka_kit.py"]),
    (["app/blocks/ka/manifest.yaml", "block_registry/kb_kit/block.json"], [], ["app/blocks/ka", "block_registry/kb_kit"]),
    (["app/blocks/ka/reasoning.py"], [], ["app/blocks/ka"]),
    (["app/blocks/ka/__pycache__/reasoning.cpython-311.pyc"], [], []),
    (["app/blocks/kc_kit.py"], ["kc_kit"], []),  # no teaching of that name: a block of its own
])
def test_leftovers_sees_what_is_there_and_only_that(tmp_path, there, gated, expect):
    _pack(tmp_path, "ka")
    _pack(tmp_path, "kb")
    for rel in there:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    if gated is not None:
        (tmp_path / "control_delete_gate.json").write_text(json.dumps({"blocks": [{"block": b} for b in gated]}), encoding="utf-8")
    assert leftovers(tmp_path) == expect
