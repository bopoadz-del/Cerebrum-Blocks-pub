"""Every teaching pack loads whole into the kernel_harness block: the model reasons on it, so a broken one teaches nothing."""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKS = sorted((ROOT / "block_store" / "packs").glob("teaching_*"))


@pytest.fixture(scope="module")
def block():
    spec = importlib.util.spec_from_file_location("kernel_harness_for_teaching", ROOT / "block_registry" / "kernel_harness" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_there_are_teaching_packs():
    assert len(PACKS) >= 2


@pytest.mark.parametrize("pack", PACKS, ids=lambda p: p.name)
def test_a_teaching_pack_is_published_whole_and_says_what_it_is(block, tmp_path, pack):
    manifest = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["id"] == pack.name and manifest["for_block"] == "kernel_harness"
    raw = (pack / manifest["teaching"]).read_bytes()
    out = block.Assistant(tmp_path / "company", "Any company").load_knowledge([("teaching.json", raw)], publish=True)
    assert out["status"] == "ok", [i for i in out["items"] if i["error"]]
    taught = json.loads(raw)
    assert len(out["items"]) == len(taught["kernels"]) + len(taught["formulas"])
    assert all(k["source"] and len(k["steps"]) >= 2 and k["examples"] for k in taught["kernels"])


def test_two_teaching_packs_live_in_one_company(block, tmp_path):
    assistant = block.Assistant(tmp_path / "company", "Any company")
    for pack in PACKS[:2]:
        assert assistant.load_knowledge([("teaching.json", (pack / "teaching.json").read_bytes())], publish=True)["status"] == "ok"
    names = {k["name"] for k in assistant.harness.kernels.index("anyone")}
    assert {k["name"] for p in PACKS[:2] for k in json.loads((p / "teaching.json").read_text(encoding="utf-8"))["kernels"]} <= names


def test_no_word_of_the_old_rule_engine_is_left():
    for pack in PACKS:
        assert not re.search(r"INV-[A-Z]|design_basis|invariants\.yaml|kit_engine", (pack / "teaching.json").read_text(encoding="utf-8")), pack.name
