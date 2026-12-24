"""A call that names a customer works on that customer's corrections and on no others, in every operation."""
from __future__ import annotations

import json

import pytest

from app.blocks.learning_engine import LearningEngineBlock
from app.core.learning_store import FileLearningStore, MemoryLearningStore
from block_registry.learning_engine.block import run


@pytest.fixture
def ask(tmp_path):
    store = str(tmp_path / "learned.json")

    def call(operation, customer=None, **given):
        return run(input={"operation": operation, **given}, store_path=store, **({"customer": customer} if customer else {}))

    call.store = store
    call.record = lambda customer, formula, predicted, actual, **more: call(
        "record_correction", customer, correction_data={"formula_id": formula, "predicted": predicted, "actual": actual, **more})
    return call


@pytest.fixture
def two(ask):
    """Alpha's prices turn out twice what was predicted, five times; Beta's one at a half; one more is of nobody."""
    for n in range(1, 6):
        ask.record("Alpha", "price", 100 * n, 200 * n)
    ask.record("Beta", "price", 100, 50)
    ask.record(None, "price", 10, 11)
    return ask


def test_a_customer_is_told_of_its_own_corrections_only(two):
    of = {who: two("status", who) for who in ("Alpha", "Beta", "Gamma", None)}
    assert of["Alpha"]["formula_summary"]["price"]["samples"] == 5 and of["Alpha"]["customer"] == "Alpha"
    assert of["Alpha"]["formula_summary"]["price"]["coefficients"] == {"scale": 2.0, "bias": 0.0}
    assert of["Beta"]["formula_summary"]["price"]["samples"] == 1 and of["Beta"]["formula_summary"]["price"]["coefficients"] == {"scale": 1.0, "bias": 0.0}
    assert (of["Gamma"]["status"], of["Gamma"]["total_formulas"], of["Gamma"]["formula_summary"]) == ("success", 0, {})
    assert of[None]["formula_summary"]["price"]["samples"] == 1 and "name the customer" in of[None]["note"]
    assert "Alpha" not in json.dumps([of["Beta"], of["Gamma"], of[None]])


def test_a_correction_of_one_customer_is_not_fitted_with_those_of_another(two):
    for n in range(2, 6):
        out = two.record("Beta", "price", 100 * n, 50 * n)
    assert (out["customer"], out["sample_count"], out["updated_coefficients"]) == ("Beta", 5, {"scale": 0.5, "bias": 0.0})


def test_one_customer_resets_its_own_formula_and_no_other(two):
    refused = two("reset", "Gamma", formula_id="price")
    assert refused["status"] == "error" and "'Gamma'" in refused["error"]
    assert two("reset", "Beta", formula_id="price")["status"] == "success"
    assert two("status", "Beta")["total_formulas"] == 0
    assert two("status", "Alpha")["formula_summary"]["price"]["samples"] == 5 and two("status")["formula_summary"]["price"]["samples"] == 1
    assert two("reset", formula_id="price")["status"] == "success"
    with open(two.store, encoding="utf-8") as file:
        kept = json.load(file)
    assert kept["formulas"] == {} and list(kept["customers"]) == ["Alpha"]


def test_tune_and_promote_leave_the_other_customers_as_they_are(two):
    assert two("tune", "Gamma")["status"] == two("promote", "Gamma")["status"] == "error"
    tuned = two("tune", "Beta", formula_id="price", execution_history=[{"predicted": 300, "actual": 150}])
    assert tuned["updated_coefficients"] == {"price": {"scale": 0.5, "bias": 0.0}}
    assert two("promote", "Beta")["promotion_results"]["price"]["sample_count"] == 1
    assert two("status", "Alpha")["formula_summary"]["price"]["coefficients"] == {"scale": 2.0, "bias": 0.0}
    other = two("tune", "Beta", formula_id="price", execution_history=[{"predicted": 1, "actual": 2, "customer": "Alpha"}])
    assert other["status"] == "error" and "'Alpha'" in other["error"] and "'Beta'" in other["error"]


def test_the_units_of_one_customer_do_not_bind_another(ask):
    ask.record("Alpha", "bill", 1250.125, 1187.619, currency="KWD")
    assert ask.record("Beta", "bill", 150000, 148200, currency="JPY")["status"] == "success"
    assert ask.record("Alpha", "bill", 150000, 148200, currency="JPY")["status"] == "error"
    assert [ask("status", who)["formula_summary"]["bill"]["currency"] for who in ("Alpha", "Beta")] == ["KWD", "JPY"]


@pytest.mark.parametrize("request_says", [{"customer": "Alpha"}, {"correction_data": {"customer": "Alpha"}}])
@pytest.mark.parametrize("operation", ["status", "reset", "tune", "promote"])
def test_a_request_cannot_name_another_customer_than_the_product(two, operation, request_says):
    out = run(input={"operation": operation, "formula_id": "price", **request_says}, store_path=two.store, customer="Beta")
    assert out["status"] == "error" and "customer" in out["error"]
    assert two("status", "Alpha")["formula_summary"]["price"]["samples"] == 5


@pytest.mark.parametrize("wrong", ["", "  ", 5, ["Alpha"]])
@pytest.mark.parametrize("operation", ["status", "reset", "tune", "promote"])
def test_a_customer_that_is_no_name_is_refused(two, operation, wrong):
    out = run(
        input={"operation": operation, "formula_id": "price"}, store_path=two.store, customer=wrong)
    assert out["status"] == "error" and "customer must be text" in out["error"]


def test_a_store_of_before_is_parted_by_the_name_on_each_correction(ask):
    """Written by the version that held all customers in one formula: scale and bias were of all of them together."""
    samples = [{"predicted": 100 * n, "actual": 200 * n, "customer": "Alpha", "ts": n} for n in range(1, 13)]
    samples += [{"predicted": 100, "actual": 50, "customer": "Beta", "ts": 13}, {"predicted": 10, "actual": 11, "ts": 14}]
    old = {"samples": samples, "executions": 14, "tier": "silver", "coefficients": {"scale": 2.1875, "bias": -75.0}, "created_at": 1, "last_mae": 0.01, "currency": "KWD"}
    alone = {"samples": [{"predicted": 1, "actual": 2, "ts": 1}], "executions": 1, "tier": "bronze", "coefficients": {"scale": 1.0, "bias": 0.0}, "created_at": 1}
    with open(ask.store, "w", encoding="utf-8") as file:
        json.dump({"formulas": {"price": old, "hours": alone}, "history": []}, file)
    alpha, beta, nobody = (ask("status", who)["formula_summary"] for who in ("Alpha", "Beta", None))
    assert (alpha["price"]["samples"], alpha["price"]["coefficients"], alpha["price"]["tier"], alpha["price"]["currency"]) == (12, {"scale": 2.0, "bias": 0.0}, "silver", "KWD")
    assert (beta["price"]["samples"], beta["price"]["coefficients"], beta["price"]["tier"]) == (1, {"scale": 1.0, "bias": 0.0}, "bronze")
    assert (nobody["price"]["samples"], nobody["hours"]["samples"]) == (1, 1) and "price" in alpha and "hours" not in alpha
    ask.record("Beta", "price", 200, 100, currency="KWD")
    assert [ask("status", who)["formula_summary"]["price"]["samples"] for who in ("Alpha", "Beta", None)] == [12, 2, 1]


def test_a_store_whose_customers_cannot_be_read_is_left_as_it_is(ask):
    for wrong in ([], {"Alpha": []}, {"Alpha": {"price": {"samples": [{"predicted": "x", "actual": 1}]}}}):
        text = json.dumps({"formulas": {}, "customers": wrong})
        with open(ask.store, "w", encoding="utf-8") as file:
            file.write(text)
        assert ask.record("Alpha", "price", 1, 2)["status"] == "error"
        with open(ask.store, encoding="utf-8") as file:
            assert file.read() == text


async def test_the_new_fit_after_a_drift_is_of_that_customer(tmp_path, monkeypatch):
    """100 exact corrections, then prices 40% higher: the fit made elsewhere reads and writes Alpha's formula, not Beta's."""
    block = LearningEngineBlock(config={"storage_backend": FileLearningStore(str(tmp_path / "s.json"))})
    monkeypatch.setattr("app.dependencies.get_block_instance", lambda name: block)

    async def record(customer, predicted, actual):
        return await block.process({"operation": "record_correction", "correction_data": {"formula_id": "price", "predicted": predicted, "actual": actual}}, {"customer": customer})

    await record("Beta", 100, 100)
    for _ in range(40):
        await record("Alpha", 100, 100)
    out = None
    for _ in range(40):
        out = await record("Alpha", 100, 190)
        if out["credibility"]["drift_detected"]:
            break
    assert out["credibility"]["drift_detected"] is True
    state = block._store.load()
    assert {event["customer"] for event in state["drift_events"]} == {"Alpha"} and state["formulas"] == {}
    assert state["customers"]["Beta"]["price"]["coefficients"] == {"scale": 1.0, "bias": 0.0}
    assert len(block.get_correction_history("price", "Alpha")) > 40 and len(block.get_correction_history("price", "Beta")) == 1
    assert block.get_correction_history("price") == []
    from app.tasks.learning_retrain import retrain_formula

    assert block.set_coefficients("price", {"scale": 9.0, "bias": 0.0}, "Alpha") is True  # a bad fit, so that a new one is better
    done = retrain_formula.delay("price", "Alpha")
    assert done["status"] == "updated"
    assert block._store.load()["customers"]["Alpha"]["price"]["coefficients"] == done["coefficients"]
    assert retrain_formula.delay("price")["reason"] == "insufficient_history"


async def test_without_a_customer_nothing_is_said_of_customers():
    block = LearningEngineBlock(config={"storage_backend": MemoryLearningStore()})
    out = await block.process({"operation": "record_correction", "correction_data": {"formula_id": "a", "predicted": 1, "actual": 1}})
    status = await block.process({"operation": "status"})
    assert "customer" not in out and "customer" not in status and "note" not in status and "customers" not in block._store.load()
