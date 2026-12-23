"""learning_engine: what earns a tier, what is refused, and two calls at once."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.blocks import get_block

from app.blocks.learning_engine import LearningEngineBlock
from app.core.learning_store import FileLearningStore, MemoryLearningStore

FOLDER = Path(__file__).resolve().parents[2] / "block_registry" / "learning_engine"

#: Twelve corrections with nothing in common: the best line through them is far out.
WILD = [10, 900, 40, 700, 5, 1000, 20, 650, 15, 800, 30, 950]


def _block(store=None, **config):
    return LearningEngineBlock(config={"storage_backend": store or MemoryLearningStore(), **config})


def _run(block, given, params=None):
    return asyncio.run(block.process(given, params))


def _correct(block, formula, predicted, actual):
    return _run(block, {"operation": "record_correction", "correction_data": {"formula_id": formula, "predicted": predicted, "actual": actual}})


def test_runs_alone_do_not_earn_a_tier():
    good, wild = _block(), _block()
    for i, actual in enumerate(WILD):
        steady = _correct(good, "rate", 100 + i, 2 * (100 + i) + 3)
        poor = _correct(wild, "rate", 100 + i, actual)
    assert (steady["tier_level"], steady["tier_gated_by"]) == ("silver", "exec_count")
    assert (poor["tier_level"], poor["promotion_flag"], poor["tier_gated_by"]) == ("bronze", False, "mae_threshold")
    promoted = _run(wild, {"operation": "promote", "formula_id": "rate"})["promotion_results"]["rate"]
    assert (promoted["promoted"], promoted["tier_gated_by"]) == (False, "mae_threshold")
    tuned = _run(wild, {"action": "tune", "formula_id": "rate"})["tune_results"]["rate"]
    assert tuned["mae"] > 0.05 and tuned["tier_gated_by"] == "mae_threshold"


def test_the_limit_is_the_setting_and_a_tier_held_is_kept():
    loose = _block(promotion_mae_threshold=5)
    for i, actual in enumerate(WILD):
        out = _correct(loose, "rate", 100 + i, actual)
    assert out["tier_level"] == "silver"
    store = loose._store
    strict = _block(store)
    out = _correct(strict, "rate", 500, 1)
    assert (out["tier_level"], out["tier_gated_by"]) == ("silver", "mae_threshold")


def test_a_formula_at_the_top_is_held_back_by_nothing():
    block = _block()
    for i in range(200):
        out = _correct(block, "rate", 100 + i, 100 + i)
    assert (out["tier_level"], out["tier_gated_by"], out["promotion_flag"]) == ("platinum", None, True)


@pytest.mark.parametrize("predicted,actual", [(0, 0), (0, 12.5), (40, 0), ("1,250", "1300")])
def test_a_figure_of_nothing_is_a_figure(predicted, actual):
    block = _block()
    out = _correct(block, "delay_days", predicted, actual)
    assert out["status"] == "success" and out["sample_count"] == 1
    kept = block.get_correction_history("delay_days")[0]
    assert (kept["predicted"], kept["actual"]) == (float(str(predicted).replace(",", "")), float(actual))


@pytest.mark.parametrize("given", [{}, None, 12345, "   ", {"text": "  ", "input": " ", "query": " "}, {"formula_id": "rate"}, {"action": "learn"}, {"operation": ""}])
def test_no_operation_is_refused(given):
    out = _run(_block(), given)
    assert out["status"] == "error" and any(why in out["error"] for why in ("name the operation", "must be an object", "are given and differ", "Unknown operation: learn"))


@pytest.mark.parametrize("given,says", [
    ({"formula_id": "a", "predicted": "many", "actual": 1}, "predicted must be a number"),
    ({"formula_id": "a", "predicted": 1, "actual": True}, "actual must be a number"),
    ({"formula_id": "a", "predicted": float("nan"), "actual": 1}, "predicted must be a number"),
    ({"formula_id": "a", "predicted": [1], "actual": 1}, "predicted must be a number"),
    ({"formula_id": "a", "predicted": 0}, "predicted and actual values required"),
    ({"formula_id": 7, "predicted": 1, "actual": 1}, "formula_id must be"),
    ({"formula_id": "  ", "predicted": 1, "actual": 1}, "formula_id must be"),
])
def test_a_bad_correction_is_refused_and_nothing_is_recorded(given, says):
    block = _block()
    out = _run(block, {"operation": "record_correction", "correction_data": given})
    assert out["status"] == "error" and says in out["error"]
    assert _run(block, {"operation": "status"})["total_formulas"] == 0


@pytest.mark.parametrize("operation", ["tune", "promote", "reset"])
def test_working_on_a_formula_nobody_recorded_is_no_success(operation):
    block = _block()
    assert _run(block, {"operation": operation, "formula_id": "rate"})["status"] == "error"
    _correct(block, "other", 1, 2)
    out = _run(block, {"operation": operation, "formula_id": "rate"})
    assert out["status"] == "error" and "rate" in out["error"]


def test_tuning_takes_a_history_from_outside_and_refuses_a_broken_one():
    block = _block(min_samples_for_training=99)
    _correct(block, "rate", 100, 150)
    out = _run(block, {"operation": "tune", "formula_id": "rate"})
    assert out["status"] == "error" and out["formulas_tuned"] == 0
    more = [{"predicted": 200, "actual": 300}, {"predicted": 400, "actual": 600}]
    fit = _run(block, {"operation": "tune", "formula_id": "rate", "execution_history": more})["tune_results"]["rate"]
    assert fit["coefficients"]["scale"] == pytest.approx(1.5)
    for broken in ("x", [5], [{"predicted": 1}], [{"predicted": 1, "actual": "x"}]):
        assert _run(block, {"operation": "tune", "formula_id": "rate", "execution_history": broken})["status"] == "error"


def test_two_calls_at_once_lose_nothing_and_never_save_together(tmp_path):
    class Slow(FileLearningStore):
        inside = most = 0

        def save(self, state):
            Slow.inside += 1
            Slow.most = max(Slow.most, Slow.inside)
            time.sleep(0.002)
            super().save(state)
            Slow.inside -= 1

    store = Slow(str(tmp_path / "learning.json"))
    block = _block(store)
    calls = [threading.Thread(target=_correct, args=(block, f"formula_{n % 3}", n, n + 1)) for n in range(24)]
    for call in calls:
        call.start()
    for call in calls:
        call.join()
    on_disk = json.loads((tmp_path / "learning.json").read_text(encoding="utf-8"))["formulas"]
    assert {name: len(f["samples"]) for name, f in on_disk.items()} == {"formula_0": 8, "formula_1": 8, "formula_2": 8}
    assert Slow.most == 1
    again = _run(_block(FileLearningStore(str(tmp_path / "learning.json"))), {"operation": "status"})
    assert again["total_formulas"] == 3  # and a restart finds them


@pytest.mark.parametrize("operation", ["record_correction", "tune", "promote", "reset"])
def test_a_storage_that_does_not_take_a_change_is_an_error_and_holds_what_it_held(tmp_path, operation):
    class Full(FileLearningStore):
        full = False

        def save(self, state):
            if self.full:
                raise OSError("disk full")
            super().save(state)

    store = Full(str(tmp_path / "learning.json"))
    block = _block(store)
    for actual in (12, 24):
        assert _correct(block, "rate", actual - 2, actual)["saved"] is True
    before = (tmp_path / "learning.json").read_text(encoding="utf-8")
    store.full = True
    request = {"operation": operation, "formula_id": "rate", "predicted": 30, "actual": 36}
    out = _run(block, request)
    assert out["status"] == "error" and out["saved"] is False and "did not take" in out["error"]
    assert (tmp_path / "learning.json").read_text(encoding="utf-8") == before
    store.full = False
    assert _run(block, {"operation": "status"})["formula_summary"]["rate"]["samples"] == 2
    assert _run(block, request)["saved"] is True


# ── found by a second pair of eyes ─────────────────────────────────────


def test_a_stored_file_cut_in_half_is_not_written_over(tmp_path):
    """It was taken for an empty history, and the next correction saved over all that was learned."""
    path = tmp_path / "learning.json"
    first = _block(FileLearningStore(str(path)))
    for predicted, actual in ((10, 12), (20, 24), (30, 36)):
        _correct(first, "rate", predicted, actual)
    whole = path.read_text(encoding="utf-8")
    path.write_text(whole[: len(whole) // 2], encoding="utf-8")

    second = _block(FileLearningStore(str(path)))
    assert _correct(second, "rate", 40, 48)["status"] == "error"
    assert _run(second, {"operation": "status"})["status"] == "error"
    assert path.read_text(encoding="utf-8") == whole[: len(whole) // 2]

    path.write_text(whole, encoding="utf-8")  # put right by whoever holds it: the same block goes on from there
    assert _correct(second, "rate", 40, 48)["sample_count"] == 4


def test_a_storage_away_for_a_moment_loses_nothing():
    class Away(MemoryLearningStore):
        away = False

        def load(self):
            if self.away:
                raise OSError("away")
            return super().load()

    store = Away()
    assert _correct(_block(store), "rate", 10, 11)["sample_count"] == 1
    store.away = True
    block = _block(store)
    assert _correct(block, "rate", 20, 22)["status"] == "error"
    store.away = False
    assert _correct(block, "rate", 20, 22)["sample_count"] == 2


def test_a_decimal_comma_is_not_read_ten_times_too_large():
    block = _block()
    assert _correct(block, "rate", "12,5", 13)["status"] == "error"
    assert _correct(block, "rate", "1,250.5", "1,300")["status"] == "success"
    assert block.get_correction_history("rate")[0]["predicted"] == 1250.5


# ── found by a third pair of eyes ──────────────────────────────────────


def _adapter():
    spec = importlib.util.spec_from_file_location("learning_engine_adapter", FOLDER / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


def _record(formula="rate", predicted=100, actual=110):
    return {"operation": "record_correction", "correction_data": {"formula_id": formula, "predicted": predicted, "actual": actual}}


@pytest.mark.parametrize("operation", ["record_correction", "tune", "promote", "reset"])
def test_what_is_held_in_memory_only_is_never_called_saved(operation):
    """It said saved: true, and the next call knew nothing of it."""
    for block in (LearningEngineBlock(), _block(MemoryLearningStore())):
        for actual in (110, 120):
            assert _correct(block, "rate", 100, actual)["saved"] is False
        out = _run(block, {**_record(), "operation": operation, "formula_id": "rate"})
        assert (out["status"], out["saved"]) == ("success", False) and "memory only" in out["note"]
        assert _run(block, {"operation": "status"})["kept_in"] == "memory only"


def test_the_adapter_says_that_nothing_is_saved_when_it_is_given_no_place():
    run = _adapter()
    for _ in range(2):
        out = run(input=_record())
        assert (out["status"], out["saved"], out["sample_count"]) == ("success", False, 1) and "store_path" in out["note"]
    assert run(input={"operation": "status"})["total_formulas"] == 0


def test_the_adapter_learns_from_call_to_call_in_a_file(tmp_path):
    run, path = _adapter(), str(tmp_path / "kept" / "learning.json")
    # actual = 1.2 x predicted + 5
    counts = [run(input=_record("slab", x, 1.2 * x + 5), store_path=path)["sample_count"] for x in (100, 200, 400, 800)]
    last = run(store_path=path, **_record("slab", 1000, 1205))
    assert counts == [1, 2, 3, 4] and (last["saved"], last["sample_count"]) == (True, 5)
    assert last["updated_coefficients"] == {"scale": pytest.approx(1.2), "bias": pytest.approx(5)}
    status = run(input={"operation": "status"}, store_path=path)
    assert (status["total_formulas"], status["kept_in"]) == (1, "a store that lasts")
    assert run(input={"operation": "tune", "formula_id": "slab"}, storage_backend=FileLearningStore(path))["saved"] is True


def test_the_place_is_the_programs_to_name_and_never_the_requests(tmp_path):
    out = _adapter()(input={**_record(), "store_path": str(tmp_path / "theirs.json")})
    assert out["status"] == "error" and "'store_path'" in out["error"] and list(tmp_path.iterdir()) == []
    assert _adapter()(input=_record())["saved"] is False
    assert _adapter()(input=_record(), store_path="  ")["status"] == _adapter()(input=_record(), store_path=5)["status"] == "error"


def test_two_engines_on_one_file_keep_what_each_was_told(tmp_path):
    """The second one saved over the first: the file held Y and not X, and both had been called saved."""
    path = str(tmp_path / "learning.json")
    one, two = _block(FileLearningStore(path)), _block(FileLearningStore(path))
    assert _correct(one, "x", 1, 2)["saved"] and _correct(two, "y", 3, 4)["saved"] and _correct(one, "y", 5, 6)["sample_count"] == 2
    assert _run(two, {"operation": "reset", "formula_id": "x"})["saved"]
    assert _run(one, {"operation": "status"})["formula_summary"].keys() == {"y"}
    assert len(json.loads(Path(path).read_text(encoding="utf-8"))["formulas"]["y"]["samples"]) == 2


def test_many_engines_on_one_file_in_threads_and_in_processes_lose_nothing(tmp_path):
    path = str(tmp_path / "learning.json")
    code = """
import sys
sys.path.insert(0, sys.argv[1])
import block
for n in range(12):
    out = block.run(input={"operation": "record_correction", "correction_data": {"formula_id": sys.argv[3], "predicted": n + 1, "actual": n + 2}}, store_path=sys.argv[2])
    assert out["saved"] is True, out
"""
    others = [subprocess.Popen([sys.executable, "-I", "-c", code, str(FOLDER), path, name], stderr=subprocess.PIPE, text=True) for name in ("a", "b")]
    done = []

    def here(name):
        for n in range(8):
            done.append(_correct(_block(FileLearningStore(path)), name, n + 1, n + 3)["saved"])

    threads = [threading.Thread(target=here, args=(name,)) for name in ("a", "c", "c")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for other in others:
        _, said = other.communicate(timeout=120)
        assert other.returncode == 0, said
    assert done == [True] * 24
    kept = json.loads(Path(path).read_text(encoding="utf-8"))["formulas"]
    assert {name: len(f["samples"]) for name, f in kept.items()} == {"a": 20, "b": 12, "c": 16}
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("wrong,says", [
    ({"formulas": []}, "formulas are not an object"), ([1, 2], "no learning state"), ({"formulas": {"rate": 5}}, "'rate' is no object"),
    ({"formulas": {"rate": {"samples": [{"predicted": "many"}]}}}, "corrections of 'rate'"), ({"formulas": {"rate": {"tier": "diamond"}}}, "'rate' cannot be read"),
    ({"formulas": {}, "history": {}}, "history are not a list"),
])
def test_a_file_of_another_shape_is_refused_in_words_and_left_alone(tmp_path, wrong, says):
    path = tmp_path / "learning.json"
    path.write_text(json.dumps(wrong), encoding="utf-8")
    for request in (_record(), {"operation": "status"}):
        out = _run(_block(FileLearningStore(str(path))), request)
        assert out["status"] == "error" and says in out["error"] and "attribute" not in out["error"]
    assert json.loads(path.read_text(encoding="utf-8")) == wrong


def test_the_settings_on_the_card_work_through_the_adapter(tmp_path):
    run, path = _adapter(), str(tmp_path / "learning.json")
    assert run(input=_record("a", 1, 2), store_path=path, min_samples_for_training=2)["auto_tuned"] is False
    assert run(input=_record("a", 2, 4), store_path=path, min_samples_for_training=3)["auto_tuned"] is False
    assert run(input=_record("a", 3, 6), store_path=path, min_samples_for_training=3)["auto_tuned"] is True
    for i, actual in enumerate(WILD):
        strict = run(input=_record("wild", 100 + i, actual), store_path=path)
    assert strict["tier_level"] == "bronze"
    assert run(input=_record("wild", 500, 500), store_path=path, promotion_mae_threshold=5)["tier_level"] == "silver"
    for wrong in ({"promotion_mae_threshold": 0}, {"promotion_mae_threshold": "low"}, {"min_samples_for_training": 1}, {"min_samples_for_training": 2.5}):
        out = run(input=_record("a", 1, 2), store_path=path, **wrong)
        assert out["status"] == "error" and next(iter(wrong)) in out["error"]


def test_a_history_from_outside_is_of_one_formula():
    block = _block()
    _correct(block, "a", 1, 2), _correct(block, "b", 1, 3)
    history = [{"predicted": 2, "actual": 4}, {"predicted": 3, "actual": 6}]
    assert "give formula_id" in _run(block, {"operation": "tune", "execution_history": history})["error"]
    assert _run(block, {"operation": "tune", "formula_id": "a", "execution_history": history})["updated_coefficients"]["a"]["scale"] == pytest.approx(2)


@pytest.mark.parametrize("pairs,scale,bias", [
    ([(0.001, 0.0021), (0.002, 0.0041), (0.004, 0.0081)], 2, 0.0001),  # a bias of four decimals was rounded away
    ([(100, 120)] * 3, 1.2, 0), ([(0, 7), (0, 9)], 1, 8), ([(1e12, 3e12), (2e12, 5e12)], 2, 1e12),
])
def test_the_line_is_the_one_through_the_corrections(pairs, scale, bias):
    block = _block()
    for predicted, actual in pairs:
        _correct(block, "a", predicted, actual)
    fit = _run(block, {"operation": "tune", "formula_id": "a"})["tune_results"]["a"]["coefficients"]
    assert (fit["scale"], fit["bias"]) == (pytest.approx(scale), pytest.approx(bias))


def test_a_figure_too_large_is_refused():
    assert "too large" in _correct(_block(), "a", 1e300, 1)["error"] and _correct(_block(), "a", 10 ** 400, 1)["status"] == "error"


def test_the_block_loads_by_name_and_its_card_says_what_it_gives(tmp_path):
    card = json.loads((FOLDER / "block.json").read_text(encoding="utf-8"))
    block = get_block("learning_engine")(config={"storage_backend": FileLearningStore(str(tmp_path / "a.json"))})
    assert card["version"] == block.version and {"input", "store_path", *block.default_config} == {i["name"] for i in card["inputs"]}
    first, second = (asyncio.run(block.execute(_record(), {}))["result"] for _ in range(2))
    assert (first["sample_count"], second["sample_count"], second["saved"]) == (1, 2, True)
    assert set(first) - {"status", "formula_id", "auto_tuned"} <= {o["name"] for o in card["outputs"]}


def test_the_folder_works_alone_in_an_empty_place(tmp_path):
    shutil.copytree(FOLDER, tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    code = """
import json, os, sys
os.chdir(sys.argv[1]); sys.path.insert(0, "part")
import block
given = {"operation": "record_correction", "correction_data": {"formula_id": "a", "predicted": 4, "actual": 5}}
out = [block.run(input=given, store_path="kept.json"), block.run(input=given, store_path="kept.json"), block.run(), block.run(input=5)]
print(json.dumps({"out": out, "others": [m for m in sys.modules if m.split(".")[0] in ("app", "block_registry", "numpy")]}))
"""
    done = subprocess.run([sys.executable, "-I", "-c", code, str(tmp_path)], capture_output=True, text=True, check=True)
    got = json.loads(done.stdout)
    assert got["others"] == [] and [o["status"] for o in got["out"]] == ["success", "success", "error", "error"]
    assert got["out"][1]["sample_count"] == 2 and (tmp_path / "kept.json").is_file()


def test_the_credibility_ladder_is_the_stores():
    """The block carries its own copy, for a product that has only this folder."""
    theirs = Path(__file__).resolve().parents[2] / "app" / "core" / "credibility.py"
    assert (FOLDER / "learning_core" / "credibility.py").read_text(encoding="utf-8") == theirs.read_text(encoding="utf-8")
