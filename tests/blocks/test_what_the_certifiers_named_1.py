"""The faults an independent certifier named, 24 Dec 2026 (first share). Each is asked through the block's own card."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

STORE = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _own_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


def run(block: str, input=None, **beside):
    spec = importlib.util.spec_from_file_location(f"card_{block}", STORE / "block_registry" / block / "block.py")
    card = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(card)
    return card.run(input=input, **beside)


def refused(block: str, input=None, **beside) -> str:
    with pytest.raises(RuntimeError) as why:
        run(block, input, **beside)
    return str(why.value)


@pytest.mark.parametrize("evidence", ["   ", [""], [None], [{}], [{"text": " "}], True])
def test_blank_evidence_is_none(evidence):
    assert "c1" in refused("evidence_or_refuse", {"claims": [{"id": "c1", "evidence": evidence}]})


def test_one_text_is_one_piece_of_evidence():
    assert run("evidence_or_refuse", {"claims": [{"id": "c1", "evidence": "spec p2"}]})["verdicts"][0]["evidence_count"] == 1


def test_a_search_that_is_no_object_and_a_place_that_is_true():
    assert "object" in refused("task_listing", 5, operation="filter_search")
    refused("task_listing", {"listing": {"title": "x", "category": "admin", "location": {"lat": True, "lng": True}}}, operation="create")


def test_an_offer_keeps_what_the_product_said():
    place = {"task_id": "T", "provider_id": "A", "amount": 90, "currency": "SAR"}
    task = {"budget": {"max": 100, "currency": "SAR"}}
    run("offer_bidding", {**place, "customer_id": None}, operation="place", task=task, customer_id="C1")
    assert "customer" in refused("offer_bidding", {"offer_id": "T:A"}, operation="accept", customer_id="C2")
    assert "budget" in refused("offer_bidding", {**place, "task_id": "U", "amount": 9000, "task": {"budget": None}}, operation="place", task=task)
    assert "limit" in refused("offer_bidding", {"offer_id": "T:A", "amount": 900}, operation="counter", customer_id="C1", max_offer_amount=500)
    run("offer_bidding", {"offer_id": "T:A", "amount": 70}, operation="counter", customer_id="C1")
    again = run("offer_bidding", place, operation="place", task=task, customer_id="C1")
    assert (again["amount"], again["state"], again["idempotent"]) == (70, "countered", True)


def test_escrow_pays_what_was_asked_or_nothing():
    said = {"platform_fee_rate": "0.1"}
    run("payment_escrow", {"payment_id": "P", "amount": "10.125"}, operation="hold", currency="KWD", **said)
    for operation in ("release", "refund"):
        refused("payment_escrow", {"payment_id": "P", "amount": 4}, operation=operation)
    assert run("payment_escrow", {"payment_id": "P"})["remaining"] == "10.125"
    for _ in range(2):
        run("payment_escrow", {"payment_id": "P", "amount": "0.125", "release_id": None}, operation="partial_release", release_id="once")
    assert run("payment_escrow", {"payment_id": "P"})["remaining"] == "10.000"
    assert "decimals" in refused("payment_escrow", {"payment_id": "Q", "amount": "10.125"}, operation="hold", currency="SAR", **said)
    assert run("payment_escrow", {"amount": 1005}, operation="fee_quote", currency="JPY", **said)["platform_fee"] == "101"  # 100.5


def test_a_split_is_the_products_and_a_payout_is_not_called_paid():
    sale = {"amount_cents": 10000, "creator_id": "c", "block_id": "b", "buyer_id": "u"}
    run("payment_split", {"user_id": "c", "email": "c@example.com", "stripe_account_id": "acct"}, action="register_creator")
    sold = run("payment_split", sale, action="process_sale", platform_fee_percent=10, hold_period_days=0)
    assert sold["split"]["creator_earns_cents"] == 9000
    assert "platform_fee_percent" in refused("payment_split", {**sale, "platform_fee_percent": 0}, action="calculate_split")
    assert "already registered" in refused("payment_split", {"user_id": "c", "email": "other@example.com"}, action="register_creator")
    asked = run("payment_split", {"creator_id": "c"}, action="process_payout")
    assert (asked["status"], asked["amount"], asked["remaining_balance"]) == ("pending", "$90.00", 0)


@pytest.mark.parametrize("value, unit, verdict", [
    (5, "ksi", "pass"),  # 34.5 MPa, in 10 to 80
    (60, "ksi", "fail"),  # 413.7 MPa
    (40, "kg", "fail"),
    ("nan", "MPa", "fail"),
    (40, "MPa", "pass"),
])
def test_a_figure_is_held_against_a_range_in_the_ranges_unit(value, unit, verdict):
    context = {"material_type": "concrete", "metric": "compressive_mpa"}
    assert run("validation_pipeline_fork", {"value": value, "unit": unit, "context": context})["result"]["overall"] == verdict


def test_nobody_approves_nothing():
    ask = {"tenant_id": "t", "action_type": "pay", "target_id": "1"}
    run("governance_gate", {"action": "create_request", "requester_id": "omar", **ask})
    for nobody in (None, "  "):
        assert "approver_id" in refused("governance_gate", {"action": "approve", "approver_id": nobody, **ask})
    refused("governance_gate", {"action": "create_request", "requester_id": " ", "tenant_id": " ", "action_type": " ", "target_id": " "})


def test_an_empty_message_and_an_empty_question_are_not_sent():
    assert "nothing to send" in refused("notification", {"message": "  "}, channel="webhook")
    assert "prompt" in refused("chat", {"text": None})


def test_retrieval_without_a_project_and_a_contract_not_found():
    for nothing in (None, "  "):
        assert "project_id" in refused("rag_tenant_isolation", {"action": "plan", "project_id": nothing})
    assert "gk_projects" in refused("rag_tenant_isolation", {"action": "plan"}, project_id="p", gk_projects="training")
    found = run("rag_tenant_isolation", {"action": "scope_contract", "query": "DD-2024-118 and CC-2024-9", "docs": [{"doc_id": "DD-2024-118"}]})
    assert found["not_found"] == ["CC-2024-9"]
