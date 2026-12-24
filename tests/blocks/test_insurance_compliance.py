"""A marketplace's insurance check before a provider is sent to work, by the block ``cover_check``.

The marketplace pack (``domain_packs/marketplace_ops``) names this file. Which covers a kind of job calls for is the platform's own
list, handed over beside the input; the block has none.
"""
from importlib import import_module

import pytest

#: Made up for this test: what one platform's terms ask of two kinds of job.
TERMS = {
    "order": [{"kind": "public liability", "sum": "500000", "currency": "EUR", "source": "terms, 4.1"}, {"kind": "goods in transit", "source": "terms, 4.2"}],
    "trip": [{"kind": "motor liability", "source": "terms, 4.3"}],
}


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


def run(input, **beside):
    return import_module("block_registry.cover_check.block").run(input=input, tenant_id="market", **beside)


def policy(number, kind, valid_to="2026-12-31", **more):
    run({"action": "register", "party": "prov-1", "kind": kind, "issuer": "Made-up Mutual", "number": number, "insured": "Provider One",
         "valid_from": "2026-01-01", "valid_to": valid_to, **more})


def may_work(job, on):
    return run({"action": "check", "party": "prov-1", "on": on}, required=TERMS[job])


def test_a_provider_with_every_cover_of_the_job():
    policy("1", "public liability", sum="500000", currency="EUR")
    policy("2", "goods in transit")
    assert may_work("order", "2026-06-01")["all_in_force"] is True
    assert [gap["state"] for gap in may_work("trip", "2026-06-01")["not_in_force"]] == ["missing"]


def test_each_gap_is_named_with_the_clause_that_asks_for_it():
    policy("1", "public liability", sum="499999.99", currency="EUR")
    policy("2", "goods in transit", valid_to="2026-05-31")
    assert may_work("order", "2026-06-01")["not_in_force"] == [
        {"kind": "public liability", "state": "below_required_sum", "source": "terms, 4.1"}, {"kind": "goods in transit", "state": "expired", "source": "terms, 4.2"}]


def test_a_request_does_not_shorten_the_platforms_list():
    with pytest.raises(RuntimeError, match="not the request's to change"):
        run({"action": "check", "party": "prov-1", "on": "2026-06-01", "required": [{"kind": "goods in transit"}]}, required=TERMS["order"])


def test_an_incident_on_a_trip_is_recorded_with_the_gap_of_that_day():
    policy("3", "motor liability", valid_to="2026-05-31")
    told = {"action": "record_incident", "incident_id": "inc-1", "party": "prov-1", "on": "2026-06-01", "what": "a scratched door", "severity": "low"}
    made = run(told, required=TERMS["trip"])["incident"]
    assert (made["covers_in_force"], made["check"]["not_in_force"][0]["state"]) == ([], "expired")
    assert run(told, required=TERMS["trip"])["already_recorded"] is True
