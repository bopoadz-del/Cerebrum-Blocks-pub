"""construction_v2 gives the facts of a construction text with their sentences, and says nothing of what they mean.

It said a contract value, limits, obligations and durations, from fixed patterns: "USD 4-5 million" was a contract value of 4,
"prohibited from pouring more than 50 m3" was more than 50, "starts 3 days after A100 and takes 12 days" a duration of 3.
The reader of figures itself is held by test_text_facts.py.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.blocks.construction_v2 import ConstructionBlockV2
from app.core.data_transformer import DataTransformer
from block_registry.construction_v2.ksitetext import read_facts, unit_of
from tests.blocks.reader_sentences import FROM_THE_LANES

ROOT = Path(__file__).resolve().parents[2]
#: What this block said of a text before, and says no more.
CLAIMS = ("contract_value", "contract_values", "contract_value_amount", "retention", "clauses", "obligations", "milestones", "qa_qc", "methods", "bound", "negated", "duration", "item")


def _run(given, **params):
    return asyncio.run(ConstructionBlockV2().execute(given, params))


def _keys(value):
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    return {k for v in value for k in _keys(v)} if isinstance(value, list) else set()


@pytest.mark.parametrize("kind", ["contract", "schedule", "specification"])
def test_no_answer_says_what_a_sentence_means(kind):
    for text, expected in FROM_THE_LANES:
        out = _run({"text": text}, analysis_type=kind)["result"]
        assert len(out["facts"]) + len(out["not_read"]) == len(expected) and not set(CLAIMS) & _keys(out), text


@pytest.mark.parametrize("text,amounts", [
    ("The contract sum is USD 2.5 million.", [2500000]), ("Contract sum: SAR 45M", [45000000]), ("The Contract Price is EUR 1.250.000,00", [1250000]),
    ("Original Contract Sum SAR 10m. The revised contract sum is SAR 12m.", [10000000, 12000000]), ("The contract sum is USD 4-5 million.", [5000000]),
])
def test_amounts_are_given_with_their_sentence_and_none_is_called_the_contract_value(text, amounts):
    out = _run({"text": text}, analysis_type="contract")["result"]
    assert [f["value"] for f in out["facts"] if f["kind"] == "money"] == amounts and all("ontract" in f["sentence"] for f in out["facts"])
    assert "contract sum" in {n["name"] for n in out["named"]}


@pytest.mark.parametrize("text,volume", [("Excavate 120 m3 of soil.", 120), ("Remove 75 m3 of rock from the basement.", 75)])
def test_soil_is_never_concrete_and_no_steel_is_added(text, volume):
    result = _run({"text": text})["result"]
    assert [q["value"] for q in result["quantities"]["volume"]] == [volume] and set(result["quantities"]) == {"volume"}
    said = json.dumps(result).lower()
    assert "steel" not in said and "concrete" not in said and "rebar" not in said


def test_nothing_is_multiplied_or_added_up():
    out = _run({"text": "Room 5 m x 3 m. Place 120 m3 of fill. The 120 m3 of fill is dry."})["result"]
    assert [q["value"] for q in out["quantities"]["length"]] == [5, 3] and [q["value"] for q in out["quantities"]["volume"]] == [120, 120]
    assert set(out["quantities"]) == {"length", "volume"} and "15" not in json.dumps(out["quantities"])


def test_measurements_are_the_facts_with_a_unit_and_keep_their_sentence():
    out = _run({"text": "Do not place more than 50 m3 of C30 concrete within 5 days for SAR 4,000."})["result"]
    assert [(m["type"], m["value"], m["unit"]) for m in out["measurements"]] == [("volume", 50, "m3"), ("time", 5, "day")]
    assert all(m["sentence"].startswith("Do not") and m["words_that_decide"][:2] == ["Do not", "more than"] for m in out["measurements"])


@pytest.mark.parametrize("given", [None, {}, "", "   ", {"text": "   "}, {"text": None}, {"text": 5}, 12345, [], ["12 m"], {"file_path": "a.pdf"}])
def test_nothing_or_no_text_is_refused_with_a_reason(given):
    out = _run(given)
    assert out["status"] == "error" and out["result"]["error"]
    direct = asyncio.run(ConstructionBlockV2().process(given))
    assert direct["status"] == "error" and "text" in direct["error"].lower() and direct["facts"] == direct["measurements"] == []


@pytest.mark.parametrize("params", [{"analysis_type": "poem"}, {"analysis_type": 3}, {"max_measurements": 0}, {"max_measurements": "ten"}, {"extract_materials": "no"}])
def test_a_wrong_setting_is_refused(params):
    out = _run({"text": "Dig 5 m3 of clay."}, **params)
    assert out["status"] == "error" and next(iter(params)) in out["result"]["error"]


def test_the_settings_on_the_card_work_and_no_setting_leaves_a_fact_out():
    text = {"text": "Dig 5 m3 of clay, fix 2 t of steel."}
    assert _run(text, extract_measurements=False)["result"]["measurements"] == []
    assert _run(text, extract_quantities=False)["result"]["quantities"] == {}
    assert _run(text, extract_materials=False)["result"]["materials"] == []
    cut = _run(text, max_measurements=1)["result"]
    assert len(cut["measurements"]) == 1 and cut["metadata"]["measurements_left_out"] == 1 and len(cut["facts"]) == 2


def test_an_activity_is_given_with_every_time_in_its_line_and_none_is_called_its_duration():
    text = "Activity A110 Blinding Zone 2 5 days\nA120 starts 3 days after A100 and takes 12 days\nActivity A130 no time given\nTask CIV-1010: piling 2,5 weeks from 1 May 2027"
    out = _run(text, analysis_type="schedule")["result"]
    assert [(a["id"], [t["raw"] for t in a["times"]]) for a in out["activities"]] == [
        ("A110", ["5 days"]), ("A120", ["3 days", "12 days"]), ("A130", []), ("CIV-1010", ["2,5 weeks", "1 May 2027"])]
    assert out["activities"][1]["text"] == "A120 starts 3 days after A100 and takes 12 days"


@pytest.mark.parametrize("text,named", [("Five thousand textile samples of glass.", ["glass"]), ("Sand and tiles.", ["tile", "sand"])])
def test_a_material_is_a_word_of_its_own(text, named):
    assert [m["material"] for m in _run({"text": text})["result"]["materials"]] == named


def test_a_clause_a_sentence_names_is_named_with_the_sentence_that_decides():
    (row,) = [n for n in read_facts("No liquidated damages shall apply. The building is held.")["named"] if n["kind"] == "clause"]
    assert (row["name"], row["sentence"], row["words_that_decide"]) == ("liquidated damages", "No liquidated damages shall apply.", ["No", "shall"])


@pytest.mark.parametrize("written,unit", [("Sq. M", "m2"), ("CUBIC  METRES", "m3"), ("kN/m²", "kPa"), ("m3 per day", "m3/day"), ("parsec", None)])
def test_a_unit_is_known_however_it_is_written(written, unit):
    known = unit_of(written)
    assert (known and known[1]) == unit


def test_the_word_concrete_does_not_make_a_text_a_non_conformance_report():
    out = _run("The contract sum is USD 9,000 for concrete works.")["result"]
    assert out["metadata"]["analysis_type"] == "contract" and out["facts"][0]["value"] == 9000


def test_a_chain_to_a_model_hands_on_the_sentences_and_not_bare_figures():
    out = _run({"text": "Do not place more than 50 m3 per day. Backfill 1 250 m3."})["result"]
    text = DataTransformer()._construction_to_text(out)["text"]
    assert '50 m3 per day in: "Do not place more than 50 m3 per day."' in text and "1 250 m3 (can be read in more than one way)" in text


def test_the_block_runs_from_its_own_folder_alone(tmp_path):
    """Only the block's folder is copied out of the Store; its adapter answers twice in a row."""
    shutil.copytree(ROOT / "block_registry/construction_v2", tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    code = ("import sys; sys.path.insert(0, 'part'); from block import run\n"
            "for text in ('Dig 85 cum of clay', 'Do not fix more than 3 t of bars'):\n"
            "    f = run(input=text)['facts'][0]; print(f['value'], f['unit'], f['words_that_decide'])\n"
            "print(run(input='  ')['status'])")
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert done.stdout.splitlines() == ["85 m3 []", "3 t ['Do not', 'more than']", "error"]


@pytest.mark.parametrize("module", ["block_registry/construction_v2/ksitetext/" + name for name in (
    "__init__.py", "codes.py", "deciding.py", "document.py", "facts.py", "figures.py", "numbers.py", "onecall.py", "sentences.py", "units.py")] + ["app/blocks/construction_v2.py"])
def test_the_construction_kit_carries_the_same_code(module):
    assert (ROOT / "block_store/kits/construction/bundle" / module).read_bytes() == (ROOT / module).read_bytes()
