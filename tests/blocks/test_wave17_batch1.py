"""Commissions in several currencies."""

from app.blocks.agency_commission_engine import AgencyCommissionEngineBlock


def test_commission_currency_resolution_order():
    block = AgencyCommissionEngineBlock()
    assert block._currency({"currency": "eur"}) == "EUR"
    assert block._currency({"policy": {"currency": "gbp"}}) == "GBP"
    # Request-level currency wins over the policy-level one.
    assert (
        block._currency({"currency": "usd", "policy": {"currency": "gbp"}})
        == "USD"
    )
    assert block._currency({}) is None  # nobody said one, and the built-in schedule is nobody's contract
