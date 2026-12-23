"""learning_engine: what earns a tier, what is refused, and two calls at once."""

from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from app.blocks.learning_engine import LearningEngineBlock
from app.core.learning_store import FileLearningStore, MemoryLearningStore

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
    assert out["status"] == "error" and "name the operation" in out["error"]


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


def test_a_storage_that_fails_is_said():
    class Broken(MemoryLearningStore):
        def save(self, state):
            raise OSError("disk full")

    assert _correct(_block(), "rate", 1, 2)["saved"] is True
    assert _correct(_block(Broken()), "rate", 1, 2)["saved"] is False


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
