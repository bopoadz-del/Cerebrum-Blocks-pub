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


@pytest.mark.parametrize("pack,formula,wrong,right,expected", [
    ("rail", "rail_effective_possession_pct", {"possession_h": 8, "time_lost_h": 9}, {"time_lost_h": 8}, 0),
    ("rail", "rail_cost_per_effective_hour", {"access_cost": 10000, "possession_h": 8, "time_lost_h": 9}, {"time_lost_h": 3}, 2000),
    ("fm", "fm_counted_time", {"elapsed": 20, "stopped": 30}, {"stopped": 20}, 0),
    ("heritage", "heritage_fabric_retained_pct", {"original_quantity": 80, "removed_quantity": 90}, {"removed_quantity": 60}, 25),
    ("og_construction", "og_construction_weld_share", {"welds_counted": 60, "welds_in_total": 50}, {"welds_counted": 50}, 1),
    ("og_construction", "og_construction_tool_time_ratio", {"tool_time": 12, "shift_length": 10}, {"tool_time": 4}, 0.4),
])
def test_a_formula_refuses_what_cannot_be(block, tmp_path, pack, formula, wrong, right, expected):
    """A negative age passed for a fresh reading; more lost than there was gave a figure below nothing."""
    assistant = block.Assistant(tmp_path / "company", "Any company")
    raw = (ROOT / "block_store" / "packs" / f"teaching_{pack}" / "teaching.json").read_bytes()
    assert assistant.load_knowledge([("teaching.json", raw)], publish=True)["status"] == "ok"
    registry = assistant.harness.registry
    taught = registry.get(f"enterprise.{formula}")
    with pytest.raises(Exception, match="division by zero"):
        registry.evaluate(taught, wrong)
    assert registry.evaluate(taught, {**wrong, **right}) == pytest.approx(expected)


@pytest.mark.parametrize("pack,formula,late,early", [("rail", "rail_reading_age_min", "asked", "read"), ("fire_protection", "fire_protection_elapsed_minutes", "end", "start")])
def test_an_age_is_worked_out_from_both_dates(block, tmp_path, pack, formula, late, early):
    """With clock times alone a reading of yesterday at 14:00 was 30 minutes old at 14:30 today."""
    from datetime import datetime, timedelta

    assistant = block.Assistant(tmp_path / "company", "Any company")
    raw = (ROOT / "block_store" / "packs" / f"teaching_{pack}" / "teaching.json").read_bytes()
    assert assistant.load_knowledge([("teaching.json", raw)], publish=True)["status"] == "ok"
    registry = assistant.harness.registry
    taught = registry.get(f"enterprise.{formula}")

    def age(read, asked):
        given = {f"{side}_{part}": getattr(when, part) for side, when in ((early, read), (late, asked)) for part in ("year", "month", "day", "hour", "minute")}
        return registry.evaluate(taught, given)

    assert age(datetime(2026, 3, 4, 14, 0), datetime(2026, 3, 5, 14, 30)) == 1470
    start = datetime(2023, 12, 30, 21, 7)
    for step in range(0, 1200, 7):
        later = start + timedelta(days=step, minutes=step * 11)
        assert age(start, later) == (later - start).total_seconds() / 60
        if step:
            with pytest.raises(Exception, match="division by zero"):
                age(later, start)
