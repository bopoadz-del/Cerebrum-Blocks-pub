"""payment_split: the referrer is paid with the seller, and a sale whose shares are paid out is never held."""

import pytest

from app.blocks.payment_split import PaymentSplitBlock


@pytest.fixture(autouse=True)
def _own_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


WORLDS = [
    {"seller": "maker-1", "referrer": "friend-1", "amount": 10000, "fee": 20, "bonus": 5, "seller_gets": 7500, "bonus_is": 500},
    {"seller": "studio-7", "referrer": "blog-2", "amount": 4321, "fee": 10, "bonus": 8, "seller_gets": 3544, "bonus_is": 345},
]


async def _sold(world, hold_days=0):
    block = PaymentSplitBlock(config={"platform_fee_percent": world["fee"], "referral_bonus_percent": world["bonus"],
                                      "minimum_payout_cents": 1, "hold_period_days": hold_days})
    for who in (world["seller"], world["referrer"]):
        registered = await block.process({"user_id": who, "email": f"{who}@example.com", "stripe_account_id": f"acct-{who}"},
                                         {"action": "register_creator"})
        assert registered["registered"] is True, registered
    sold = await block.process({"amount_cents": world["amount"], "block_id": "b", "creator_id": world["seller"],
                                "buyer_id": "u", "referrer_id": world["referrer"]}, {"action": "process_sale"})
    assert (sold["split"]["creator_earns_cents"], sold["split"]["referral_bonus_cents"]) == (world["seller_gets"], world["bonus_is"]), sold
    return block, sold["transaction_id"]


async def _available(block, who):
    return (await block.process({"creator_id": who}, {"action": "creator_dashboard"}))["balance"]["available_cents"]


@pytest.mark.parametrize("world", WORLDS)
async def test_the_referrer_is_paid_the_bonus_when_the_seller_is(world):
    block, _ = await _sold(world)
    paid = await block.process({"creator_id": world["seller"]}, {"action": "process_payout"})
    assert paid["amount"] == f"${world['seller_gets'] / 100:.2f}", paid
    assert await _available(block, world["referrer"]) == world["bonus_is"]
    asked = await block.process({"creator_id": world["referrer"]}, {"action": "process_payout"})
    assert (asked["amount"], asked["remaining_balance"]) == (f"${world['bonus_is'] / 100:.2f}", 0), asked


@pytest.mark.parametrize("world", WORLDS)
async def test_the_referrer_asking_first_releases_both_shares(world):
    block, _ = await _sold(world)
    asked = await block.process({"creator_id": world["referrer"]}, {"action": "process_payout"})
    assert asked["amount"] == f"${world['bonus_is'] / 100:.2f}", asked
    assert await _available(block, world["seller"]) == world["seller_gets"]


@pytest.mark.parametrize("world", WORLDS)
async def test_a_bonus_in_its_hold_period_is_held_for_the_referrer(world):
    block, _ = await _sold(world, hold_days=14)
    report = await block.process({"creator_id": world["referrer"]}, {"action": "revenue_report"})
    assert report["balance"] == {"available": "$0.00", "held": f"${world['bonus_is'] / 100:.2f}"}, report
    early = await block.process({"creator_id": world["referrer"]}, {"action": "process_payout"})
    assert "Minimum payout" in early["error"] and early["available_balance"] == 0


@pytest.mark.parametrize("world", WORLDS)
async def test_a_released_sale_is_not_held(world):
    block, transaction = await _sold(world)
    await block.process({"creator_id": world["seller"]}, {"action": "process_payout"})
    held = await block.process({"transaction_id": transaction, "reason": "dispute"}, {"action": "hold_funds"})
    assert held["status"] == "error" and "already released" in held["error"], held
    kept = (await block.process({"transaction_id": transaction}, {"action": "get_transaction"}))["transaction"]
    assert (kept["status"], kept["released"]) == ("completed", True)


@pytest.mark.parametrize("world", WORLDS)
async def test_a_sale_not_yet_released_is_held_and_its_shares_stay_out(world):
    block, transaction = await _sold(world)
    held = await block.process({"transaction_id": transaction, "reason": "dispute"}, {"action": "hold_funds"})
    assert held == {"held": True, "transaction_id": transaction, "reason": "dispute"}
    asked = await block.process({"creator_id": world["referrer"]}, {"action": "process_payout"})
    assert asked["available_balance"] == 0 and await _available(block, world["seller"]) == 0
