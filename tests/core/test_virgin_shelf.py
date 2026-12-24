"""What a virgin boot can be given: the domain kits, each on what stands in this Store.

CI names this file by its path. The shelves it once read (``block_store/shelves``) held one edition only, the construction
container's, and went with it; a kit's own manifest says what it brings.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from app.blocks import _GENERIC_BLOCK_DEFS
from app.core.domain_kit_loader import kit_spec_map

ROOT = Path(__file__).resolve().parents[2]
MANIFESTS = {p.parent.name: p for p in (ROOT / "block_store" / "kits").glob("[!_]*/manifest.json")}
KITS = ("automotive", "construction", "insurance", "real_estate")


def _manifest(kit: str) -> dict:
    return json.loads(MANIFESTS[kit].read_text(encoding="utf-8"))


@pytest.mark.parametrize("kit", KITS)
def test_every_block_a_kit_brings_can_be_loaded(kit):
    specs = kit_spec_map()[kit]
    for name, module, cls in specs:
        assert getattr(importlib.import_module(module), cls).name == name
    reached = {name for name, _module, _cls in specs} | set(_GENERIC_BLOCK_DEFS)
    assert not set(_manifest(kit)["blocks"]) - reached, "the kit names a block nobody can load"


@pytest.mark.parametrize("kit", KITS)
def test_a_kit_names_a_container_only_when_the_store_holds_it(kit):
    named = (_manifest(kit).get("container") or {}).get("class")
    if named is None:
        assert kit not in {name for name, _module, _cls in kit_spec_map()[kit]}
    else:
        module, cls = named.rsplit(".", 1)
        assert getattr(importlib.import_module(module), cls)


def test_the_construction_kit_stands_on_its_blocks_without_a_container():
    manifest = _manifest("construction")
    brought = {name for name, _module, _cls in kit_spec_map()["construction"]}
    assert "container" not in manifest and "construction" not in brought
    assert {"construction_v2", "drawing_qto", "primavera_parser", "spec_analyzer", "bim_extractor"} <= brought
    assert not brought & {"boq_processor", "smart_orchestrator", "document_engine"}


def test_the_shelves_are_gone_with_their_loaders():
    assert not (ROOT / "block_store" / "shelves").exists()
    assert not [n for n in ("virgin_shelf", "rag_pack_loader", "source_pack_loader") if (ROOT / "app" / "core" / f"{n}.py").exists()]
