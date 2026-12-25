"""The pattern a new field's teaching is written from: it has every part its own guide asks for, it belongs to
no field, and a teaching made from it for another field loads beside it and beside a field's pack."""
from __future__ import annotations

import json
import re

import pytest

from tests.blocks.teachings import ROOT, assistant, evaluate, loaded

PACK = ROOT / "block_store" / "packs" / "teaching_pattern"
PATTERN = json.loads((PACK / "teaching.json").read_text(encoding="utf-8"))
#: What marks the other packs' fields: their tags, less what every teaching carries.
COMMON = {"teaching", "assistant", "knowledge", "pattern", "any-field"}


def others():
    return [p for p in sorted(PACK.parent.glob("teaching_*")) if p != PACK]


@pytest.mark.parametrize("method", PATTERN["kernels"], ids=lambda k: k["name"])
def test_every_method_has_the_parts_the_guide_asks_for(method):
    *_, case, missing = method["steps"]
    assert case.startswith("Worked case, with made-up numbers. Read:") and "Answer:" in case and re.search(r"Calls?:", case)
    assert missing.startswith("A good answer when ")
    called = {example["formula"].rpartition(".")[2] for example in method["examples"]}
    assert called <= {f["name"] for f in PATTERN["formulas"]}
    assert called & set(re.findall(r"teaching_pattern_\w+", " ".join(method["steps"])))
    assert "govern" in method["source"] and "made up" in method["source"]


@pytest.mark.parametrize("formula", PATTERN["formulas"], ids=lambda f: f["name"])
def test_every_formula_has_two_tests_with_different_answers(formula):
    assert len({t["expected"] for t in formula["tests"]}) >= 2 and formula["source"]


def test_the_pattern_belongs_to_no_field():
    said = set(re.findall(r"[a-z]+", (PACK / "teaching.json").read_text(encoding="utf-8").lower()))
    fields = {word for p in others() for tag in json.loads((p / "manifest.json").read_text(encoding="utf-8"))["tags"]
              if tag not in COMMON for word in re.findall(r"[a-z]+", tag.lower())}
    names = {word for p in others() for word in p.name.split("_")[1:] if len(word) > 3} - {"through", "against", "rule"}
    assert len(fields) > 20
    general = {"rule", "rules", "evidence", "contract", "contracts", "month", "and", "of", "in", "on", "the", "to", "a", "end", "limits", "record", "records", "check", "checks", "papers", "documents", "reports", "report"}
    assert not said & ((fields | names) - general)


@pytest.mark.parametrize("field,beside", [("night_desk", "money_month"), ("ward_round", "dental"), ("loan_file", "rail")])
def test_a_teaching_made_from_it_loads_beside_the_others(tmp_path, field, beside):
    first = assistant(tmp_path / "company")
    own = json.dumps(PATTERN).replace("teaching_pattern_", f"{field}_").encode("utf-8")
    raw = (PACK.parent / f"teaching_{beside}" / "teaching.json").read_bytes()
    for file in (raw, own, (PACK / "teaching.json").read_bytes()):
        assert first.load_knowledge([("teaching.json", file)], publish=True)["status"] == "ok"
    names = {k["name"] for k in first.harness.kernels.index("anyone")}
    assert {k["name"].replace("teaching_pattern_", f"{field}_") for k in PATTERN["kernels"]} <= names
    broken = json.loads(own)
    broken["kernels"][0]["examples"][0]["expected"] += 1
    refused = assistant(tmp_path / "second").load_knowledge([("teaching.json", json.dumps(broken).encode())], publish=True)
    assert refused["status"] != "ok"


@pytest.mark.parametrize("part,whole", [(3, 0), (0, 0)])
def test_a_share_of_nothing_is_refused(tmp_path, part, whole):
    made = loaded(tmp_path / "company", "pattern")
    with pytest.raises(Exception, match="zero"):
        evaluate(made, "teaching_pattern_share_percent", {"part": part, "whole": whole})
