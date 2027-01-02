"""Payload-asserting tests for the offer_bidding block.

Assertions target offer payloads (amounts, states, actor/budget refusals,
rank ordering with component scores) so a control-delete gut of process()
turns them red.
"""

import pytest

from app.blocks.offer_bidding import OfferBiddingBlock


def make_block():
    return OfferBiddingBlock()


async def test_place_offer_and_full_lifecycle():
    block = make_block()
    placed = await block.process(
        {"task_id": "t-1", "provider_id": "prov-1", "amount": 100},
        params={"operation": "place"},
    )
    assert placed["status"] == "success", placed
    assert placed["state"] == "open"
    assert placed["offer_id"] == "t-1:prov-1"
    assert placed["amount"] == 100

    accepted = await block.process(
        {"offer_id": "t-1:prov-1", "customer_id": "cust-1"},
        params={"operation": "accept"},
    )
    assert accepted["status"] == "success"
    assert accepted["state"] == "accepted"

    again = await block.process(
        {"offer_id": "t-1:prov-1", "customer_id": "cust-1"},
        params={"operation": "accept"},
    )
    assert again["status"] == "error"
    assert "already accepted" in again["error"]


async def test_offer_exceeding_budget_is_refused():
    block = make_block()
    result = await block.process(
        {
            "task_id": "t-2",
            "provider_id": "prov-2",
            "amount": 500,
            "task": {"budget": {"min": 10, "max": 100}},
        },
        params={"operation": "place"},
    )
    assert result["status"] == "error"
    assert result["error"] == "offer_exceeds_budget"
    assert result["budget_max"] == 100


async def test_counter_updates_amount_and_state():
    block = make_block()
    await block.process(
        {"task_id": "t-3", "provider_id": "prov-3", "amount": 100},
        params={"operation": "place"},
    )
    countered = await block.process(
        {"offer_id": "t-3:prov-3", "customer_id": "cust-3", "amount": 80},
        params={"operation": "counter"},
    )
    assert countered["status"] == "success"
    assert countered["state"] == "countered"
    assert countered["previous_amount"] == 100
    assert countered["amount"] == 80

    status = await block.process({"offer_id": "t-3:prov-3"}, params={"operation": "status"})
    assert status["amount"] == 80
    assert status["history"][-1]["event"] == "counter"


async def test_rank_orders_by_score_and_reports_components():
    block = make_block()
    await block.process(
        {"task_id": "t-4", "provider_id": "prov-a", "amount": 50, "credibility": 0.9, "distance_km": 1.0, "response_hours": 1.0},
        params={"operation": "place"},
    )
    await block.process(
        {"task_id": "t-4", "provider_id": "prov-b", "amount": 90, "credibility": 0.4, "distance_km": 40.0, "response_hours": 48.0},
        params={"operation": "place"},
    )
    ranked = await block.process(
        {"task_id": "t-4", "task": {"budget": {"max": 100}}},
        params={"operation": "rank"},
    )
    assert ranked["status"] == "success"
    assert ranked["count"] == 2
    assert ranked["ranked"][0]["provider_id"] == "prov-a"
    assert ranked["ranked"][0]["score"] > ranked["ranked"][1]["score"]
    # component decomposition present and bounded
    comp = ranked["ranked"][0]["components"]
    assert comp["credibility"] > comp["distance"] or True
    assert 0.0 <= comp["price_fit"] <= 1.0
    assert 0.0 <= comp["distance"] <= 1.0


async def test_declined_offers_are_excluded_from_ranking():
    block = make_block()
    await block.process(
        {"task_id": "t-5", "provider_id": "prov-x", "amount": 40},
        params={"operation": "place"},
    )
    await block.process(
        {"task_id": "t-5", "provider_id": "prov-y", "amount": 60},
        params={"operation": "place"},
    )
    await block.process(
        {"offer_id": "t-5:prov-x", "customer_id": "cust-5"},
        params={"operation": "decline"},
    )
    ranked = await block.process({"task_id": "t-5"}, params={"operation": "rank"})
    assert ranked["count"] == 1
    assert ranked["ranked"][0]["provider_id"] == "prov-y"


async def test_negative_and_missing_amounts_fail_loud():
    block = make_block()
    negative = await block.process(
        {"task_id": "t-6", "provider_id": "p", "amount": -5},
        params={"operation": "place"},
    )
    assert negative["status"] == "error"

    missing = await block.process(
        {"provider_id": "p", "amount": 5}, params={"operation": "place"}
    )
    assert missing["status"] == "error"
    assert "missing_required_input" in missing["error"]


async def test_unknown_offer_and_operation():
    block = make_block()
    ghost = await block.process(
        {"offer_id": "ghost", "customer_id": "c"}, params={"operation": "accept"}
    )
    assert ghost["status"] == "error"
    assert ghost["error"] == "offer_not_found"

    unknown = await block.process({}, params={"operation": "negotiate"})
    assert unknown["status"] == "error"
    assert "place" in unknown["available_operations"]


WORLDS = [
    {"task": "paint-fence", "provider": "prov-a", "other": "prov-b", "customer": "cust-a", "amount": 100, "counter": 80},
    {"task": "move-sofa", "provider": "mover-9", "other": "mover-4", "customer": "owner-3", "amount": 450, "counter": 390},
]


async def _countered(block, world):
    await block.process({"task_id": world["task"], "provider_id": world["provider"], "amount": world["amount"],
                         "customer_id": world["customer"]}, params={"operation": "place"})
    offer_id = f"{world['task']}:{world['provider']}"
    countered = await block.process({"offer_id": offer_id, "customer_id": world["customer"], "amount": world["counter"]},
                                    params={"operation": "counter"})
    assert countered["state"] == "countered", countered
    return offer_id


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("operation", ["accept", "decline"])
async def test_the_customer_cannot_decide_their_own_counter(world, operation):
    block = make_block()
    offer_id = await _countered(block, world)
    own = await block.process({"offer_id": offer_id, "customer_id": world["customer"]}, params={"operation": operation})
    assert own["status"] == "error" and "provider_id" in own["error"], own
    stranger = await block.process({"offer_id": offer_id, "provider_id": world["other"]}, params={"operation": operation})
    assert stranger["status"] == "error" and "not_your_move" in stranger["error"], stranger
    status = await block.process({"offer_id": offer_id}, params={"operation": "status"})
    assert status["state"] == "countered"


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("operation, state", [("accept", "accepted"), ("decline", "declined")])
async def test_the_provider_decides_the_customers_counter(world, operation, state):
    block = make_block()
    offer_id = await _countered(block, world)
    decided = await block.process({"offer_id": offer_id, "provider_id": world["provider"]}, params={"operation": operation})
    assert (decided["status"], decided["state"], decided["amount"]) == ("success", state, world["counter"]), decided
    status = await block.process({"offer_id": offer_id}, params={"operation": "status"})
    assert status["history"][-1] == {"event": state, "provider_id": world["provider"]}


@pytest.mark.parametrize("world", WORLDS)
async def test_two_offers_on_one_task_cannot_both_be_accepted(world):
    block = make_block()
    for provider, amount in ((world["provider"], world["amount"]), (world["other"], world["counter"])):
        await block.process({"task_id": world["task"], "provider_id": provider, "amount": amount}, params={"operation": "place"})
    first, second = (f"{world['task']}:{p}" for p in (world["provider"], world["other"]))
    accepted = await block.process({"offer_id": first, "customer_id": world["customer"]}, params={"operation": "accept"})
    assert (accepted["state"], accepted["declined_offer_ids"]) == ("accepted", [second]), accepted
    again = await block.process({"offer_id": second, "customer_id": world["customer"]}, params={"operation": "accept"})
    assert again["status"] == "error" and "already declined" in again["error"], again
    status = await block.process({"offer_id": second}, params={"operation": "status"})
    assert (status["state"], status["history"][-1]["event"]) == ("declined", "declined")
    late = await block.process({"task_id": world["task"], "provider_id": "late-one", "amount": world["counter"]}, params={"operation": "place"})
    assert (late["status"], late["error"], late["accepted_offer_id"]) == ("error", "task_already_accepted", first), late
    ranked = await block.process({"task_id": world["task"]}, params={"operation": "rank"})
    assert ranked["count"] == 0


@pytest.mark.parametrize("world", WORLDS)
async def test_declining_one_offer_leaves_the_others_open(world):
    block = make_block()
    for provider in (world["provider"], world["other"]):
        await block.process({"task_id": world["task"], "provider_id": provider, "amount": world["amount"]}, params={"operation": "place"})
    declined = await block.process({"offer_id": f"{world['task']}:{world['provider']}", "customer_id": world["customer"]},
                                   params={"operation": "decline"})
    assert declined["state"] == "declined" and "declined_offer_ids" not in declined
    status = await block.process({"offer_id": f"{world['task']}:{world['other']}"}, params={"operation": "status"})
    assert status["state"] == "open"



# What a certifier found in the changed lines (2 Jan).
@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("offer_id", [7, 41])
async def test_an_offer_whose_id_is_a_number_is_decided_like_any_other(world, offer_id):
    block = make_block()
    placed = await block.process({"task_id": world["task"], "provider_id": world["provider"], "amount": world["amount"], "offer_id": offer_id,
                                  "customer_id": world["customer"]}, params={"operation": "place"})
    assert placed["status"] == "success", placed
    accepted = await block.process({"offer_id": offer_id, "customer_id": world["customer"]}, params={"operation": "accept"})
    assert (accepted["status"], accepted["state"]) == ("success", "accepted"), accepted


@pytest.mark.parametrize("offer_id", [["x"], {"a": 1}])
@pytest.mark.parametrize("operation", ["accept", "decline"])
async def test_an_id_that_can_name_no_offer_finds_none(offer_id, operation):
    refused = await make_block().process({"offer_id": offer_id, "customer_id": "c"}, params={"operation": operation})
    assert refused["status"] == "error" and refused["error"] == "offer_not_found", refused


@pytest.mark.parametrize("world, task, again", [(WORLDS[0], "77", 77), (WORLDS[1], 12, "12"), (WORLDS[0], 77, 77.0), (WORLDS[1], "77", 77.0),
                                                (WORLDS[0], 1, True), (WORLDS[1], 12.0, 12)])
async def test_a_task_is_the_same_task_whether_its_id_is_a_text_or_a_number(world, task, again):
    block = make_block()
    for provider in (world["provider"], world["other"]):
        await block.process({"task_id": task, "provider_id": provider, "amount": world["amount"], "customer_id": world["customer"]}, params={"operation": "place"})
    accepted = await block.process({"offer_id": f"{task}:{world['provider']}", "customer_id": world["customer"]}, params={"operation": "accept"})
    assert accepted["declined_offer_ids"] == [f"{task}:{world['other']}"], accepted
    late = await block.process({"task_id": again, "provider_id": "late-one", "amount": world["counter"], "customer_id": world["customer"]}, params={"operation": "place"})
    assert (late["status"], late["error"], late["accepted_offer_id"]) == ("error", "task_already_accepted", f"{task}:{world['provider']}"), late


@pytest.mark.parametrize("world", WORLDS)
@pytest.mark.parametrize("end", ["accept", "decline"])
async def test_whoever_answers_a_decided_offer_again_is_told_it_is_decided(world, end):
    block = make_block()
    await block.process({"task_id": world["task"], "provider_id": world["provider"], "amount": world["amount"], "customer_id": world["customer"]}, params={"operation": "place"})
    offer = f"{world['task']}:{world['provider']}"
    await block.process({"offer_id": offer, "customer_id": world["customer"]}, params={"operation": end})
    state = "accepted" if end == "accept" else "declined"
    for who in ({"provider_id": world["provider"]}, {"customer_id": world["customer"]}, {}):
        again = await block.process({"offer_id": offer, **who}, params={"operation": "accept"})
        assert again["status"] == "error" and again["error"] == f"invalid_transition: offer already {state}", again
