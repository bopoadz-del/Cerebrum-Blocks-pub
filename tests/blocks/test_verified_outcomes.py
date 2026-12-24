"""verified_outcome_learning: figures for each project and item, from all verified outcomes, worked out by hand here."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


def run(**fields):
    """Each call a new block, as in the Store: what is known is what was kept."""
    spec = importlib.util.spec_from_file_location("adapter_outcomes", ROOT / "block_registry" / "verified_outcome_learning" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run(**fields)


def deliver(order, project="p1", supplier="s1", tenant="t", status="verified", **payload):
    return run(tenant_id=tenant, input={
        "action": "record", "project_id": project, "module": "supplier_fulfilment", "verified_by": "u1", "source_document_id": f"note {order}",
        "verification_status": status, "deduplication_key": order, "payload": {"supplier_id": supplier, "order_id": order, **payload}})


def figures(tenant="t", **where):
    items = run(tenant_id=tenant, input={"action": "profile", **where})["items"]
    assert len(items) == 1, items
    return {name: (f["value"], f["cases"]) for name, f in items[0]["figures"].items()}, items[0]


ON_TIME = {"promised_date": "2026-01-10", "delivered_date": "2026-01-10", "ordered_quantity": 100, "delivered_quantity": 100, "rejected_quantity": 0}
LATE = {"promised_date": "2026-01-10", "delivered_date": "2026-01-13", "ordered_quantity": 100, "delivered_quantity": 50, "rejected_quantity": 10, "damaged_quantity": 5}


def test_two_deliveries():
    deliver("o1", **ON_TIME)
    last = deliver("o2", **LATE)
    found, item = figures(project_id="p1")
    assert found == {
        "delay_days": (1.5, 2),              # (0 + 3) / 2
        "on_time_share": (0.5, 2),
        "fill_rate": (0.75, 2),              # (1 + 0.5) / 2
        "fill_rate_of_totals": (0.75, 2),    # 150 / 200
        "on_time_in_full_share": (0.5, 2),
        "rejected_share": (0.066667, 2),     # 10 / 150
        "damaged_share": (0.1, 1),           # 5 / 50: the other delivery says nothing of damage
    }
    assert item["item"] == {"supplier_id": "s1"} and item["outcomes"] == 2 and last["item"]["figures"] == item["figures"]
    assert not {"confidence", "reliability_classification", "recommended_reorder_point"} & set(item)


def test_what_is_not_said_is_not_nought():
    deliver("o1", **ON_TIME)
    deliver("o2", promised_date="2026-01-10", ordered_quantity=40)
    found, item = figures()
    assert found["on_time_share"] == (1.0, 1) and found["fill_rate"] == (1.0, 1) and found["on_time_in_full_share"] == (1.0, 1)
    assert item["outcomes"] == 2 and item["not_counted"] == ["1 with no promised or no delivered date: neither late nor on time",
                                                             "1 with no ordered or no delivered quantity: in no fill rate"]


def test_a_date_without_a_time_is_the_whole_day():
    deliver("o1", promised_date="2026-01-10", delivered_date="2026-01-10T17:30:00")
    assert figures()[0] == {"delay_days": (0.0, 1), "on_time_share": (1.0, 1)}
    deliver("o2", promised_date="2026-01-10T12:00:00Z", delivered_date="2026-01-10T18:00:00Z")
    assert figures()[0] == {"delay_days": (0.125, 2), "on_time_share": (0.5, 2)}  # a quarter of a day late: (0 + 0.25) / 2


def test_totals_and_orders_differ_and_units_are_not_added():
    deliver("o1", ordered_quantity=10, delivered_quantity=10, unit="t")
    deliver("o2", ordered_quantity=90, delivered_quantity=45, unit="t")
    assert figures()[0] == {"fill_rate": (0.75, 2), "fill_rate_of_totals": (0.55, 2)}  # 55 / 100
    deliver("o3", ordered_quantity=4, delivered_quantity=3, unit="pcs")
    found, item = figures()
    assert found == {"fill_rate": (0.75, 3)} and "fill_rate_of_totals is not given: the quantities are in different units" in item["not_counted"]


def test_an_order_of_nought_is_in_no_rate():
    deliver("o1", ordered_quantity=0, delivered_quantity=5)
    found, item = figures()
    assert found == {} and item["not_counted"] == ["1 with ordered_quantity 0: in no fill rate of its own"]


def test_projects_items_and_customers_apart():
    deliver("o1", **ON_TIME)
    deliver("o2", project="p2", **LATE)
    deliver("o3", supplier="s2", **LATE)
    deliver("o1", tenant="other", **LATE)
    assert len(run(tenant_id="t", input={"action": "profile"})["items"]) == 3
    assert figures(project_id="p1", item={"supplier_id": "s1"})[0]["delay_days"] == (0.0, 1)
    assert figures(project_id="p2")[0]["delay_days"] == (3.0, 1)
    assert figures(tenant="other")[0]["delay_days"] == (3.0, 1)
    one = run(tenant_id="t", input={"action": "profile", "project_id": "p2"})["profile"]
    assert one["module_events"]["supplier_fulfilment"] == [one["last_event_id"]]
    assert run(tenant_id="t", input={"action": "profile", "project_id": "p9"}) == {"profile": {}, "items": [], "figures": {}}


def test_only_the_verified_count_and_a_later_yes_counts_once():
    assert deliver("o1", status="pending", **LATE)["applied"] is False
    assert run(tenant_id="t", input={"action": "profile"})["items"] == []
    assert deliver("o1", **LATE)["applied"] is True
    assert deliver("o1", **LATE)["already_applied"] is True
    found, item = figures()
    assert found["delay_days"] == (3.0, 1) and item["outcomes"] == 1


def test_another_outcome_under_the_same_key_is_not_swallowed():
    deliver("o1", **LATE)
    with pytest.raises(RuntimeError, match="another outcome is verified under this deduplication_key"):
        deliver("o1", **ON_TIME)


def test_forecasts():
    for n, (forecast, actual) in enumerate([(100, 120), (100, 90)]):
        event = run(tenant_id="t", input={"action": "record", "project_id": "p", "module": "demand_reorder", "verified_by": "u", "verification_status": "verified",
                                          "payload": {"sku": "a", "store": "north", "period": n, "forecast_quantity": forecast, "actual_sales_quantity": actual}})["event"]
        assert event["source_document_id"] is None and event["verified_by"] == "u"
    found, item = figures()
    # +20 and -10: mean 5, mean size 15, 210 sold of 200 forecast
    assert found == {"forecast_difference": (5.0, 2), "forecast_difference_size": (15.0, 2), "actual_to_forecast": (1.05, 2)}
    assert item["item"] == {"sku": "a", "store": "north"}


def test_a_change_needs_a_baseline():
    for base, sold in ((100, 150), (0, 10), (200, 220)):
        run(tenant_id="t", input={"action": "record", "project_id": "p", "module": "promotion_effectiveness", "verified_by": "u", "verification_status": "verified",
                                  "payload": {"promotion_id": "x", "baseline_units": base, "promoted_units": sold}})
    found, item = figures()
    assert found == {"change_against_baseline": (0.3, 2)}  # (0.5 + 0.1) / 2
    assert item["not_counted"] == ["1 with baseline_units 0: in no change of its own"]


@pytest.mark.parametrize("payload, why", [
    ({"promised_date": "next week"}, "promised_date must be a date"),
    ({"ordered_quantity": "many"}, "ordered_quantity must be a number"),
    ({"delivered_quantity": float("nan")}, "delivered_quantity must be a number"),
    ({"delivered_quantity": -1}, "must not be below nought"),
    ({"promised_date": "2026-01-10T12:00:00Z", "delivered_date": "2026-01-10T12:00:00"}, "time zone"),
])
def test_what_cannot_be_read_is_not_recorded(payload, why):
    with pytest.raises(RuntimeError, match=why):
        deliver("o1", **payload)
    assert run(tenant_id="t", input={"action": "profile"})["items"] == []


def test_the_product_names_its_own_modules():
    modules = {"tenders": {"item": ["bidder"], "required": ["bidder", "tender"]}}
    said = {"action": "record", "project_id": "p", "module": "tenders", "verified_by": "u", "verification_status": "verified",
            "payload": {"bidder": "b", "tender": 1, "promised_date": "2026-01-01", "delivered_date": "2025-12-30"}}
    assert run(tenant_id="t", modules=modules, input=said)["item"]["figures"]["delay_days"] == {"value": -2.0, "cases": 1}
    assert figures()[1]["item"] == {"bidder": "b"}  # kept with the outcome
    with pytest.raises(RuntimeError, match="unknown_module:tenders"):
        run(tenant_id="t", input=said)
    with pytest.raises(RuntimeError, match="modules is said beside the input"):
        run(tenant_id="t", modules=modules, input={**said, "modules": {"x": {"item": ["y"]}}})


def test_outcomes_kept_before_today_are_read():
    from app.blocks.verified_outcome_learning import VerifiedOutcomeLearningBlock, _figures
    block = VerifiedOutcomeLearningBlock()
    old = {"id": "rl_1", "tenant_id": "t", "project_id": "p", "module": "supplier_fulfilment", "payload": {"supplier_id": "s", "order_id": "o", "ordered_quantity": "x"},
           "verified_by": "u", "deduplication_key": "", "verification_status": "verified"}
    block._events["rl_1"] = old
    block._profiles["t"] = {"module_events": {"supplier_fulfilment": ["rl_1"]}, "last_event_id": "rl_1"}
    answer = block._profile({"tenant_id": "t"})["result"]
    assert answer["profile"] == {"module_events": {"supplier_fulfilment": ["rl_1"]}, "last_event_id": "rl_1"}
    assert answer["items"][0]["item"] == {"supplier_id": "s"} and "ordered_quantity must be a number" in answer["items"][0]["not_counted"][0]
    assert _figures([]) == ({}, [])
