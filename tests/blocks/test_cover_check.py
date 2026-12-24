"""cover_check through its adapter: each call has a new instance, so what it knows it has kept. Every day is counted by hand."""
from __future__ import annotations

import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


def run(input=None, **beside):
    return import_module("block_registry.cover_check.block").run(**({} if input is None else {"input": input}), **{"tenant_id": "t1", **beside})


def refused(input=None, **beside) -> str:
    with pytest.raises(RuntimeError) as why:
        run(input, **beside)
    return str(why.value)


LIABILITY = {"action": "register", "party": "North Lifting", "kind": "public liability", "issuer": "Harbour Mutual", "number": "HM-1", "insured": "North Lifting Ltd",
             "sum": "1000000", "currency": "EUR", "valid_from": "2026-01-01", "valid_to": "2026-12-31", "file": "covers/hm-1.pdf"}
LICENCE = {"action": "register", "party": "North Lifting", "kind": "crane licence", "issuer": "Port Authority", "number": "77", "insured": "J. Doe", "valid_from": "2026-03-01", "valid_to": "2026-08-31"}


def check(on, *required, **beside):
    return run({"action": "check", "party": "North Lifting", "on": on, "required": list(required)}, **beside)


def state(on, **need):
    return check(on, {"kind": "Public  Liability", **need})["required"][0]["state"]


# -- on a day -----------------------------------------------------------------------------------------------------------------

def test_the_first_and_the_last_day_are_covered_and_no_other():
    run(LIABILITY)
    assert [state(on) for on in ("2025-12-31", "2026-01-01", "2026-12-31", "2027-01-01")] == ["not_yet_valid", "in_force", "in_force", "expired"]


def test_the_sum_the_currency_and_the_name_count():
    run(LIABILITY)
    assert state("2026-05-01", sum="1000000.00", currency="eur") == "in_force"
    assert state("2026-05-01", sum=1000001, currency="EUR") == "below_required_sum"
    assert state("2026-05-01", sum=10, currency="USD") == "other_currency"
    assert state("2026-05-01", insured="South Lifting Ltd") == "other_name"
    run(LICENCE)
    assert check("2026-05-01", {"kind": "crane licence", "sum": 5, "currency": "EUR"})["required"][0]["state"] == "sum_not_stated"


def test_two_small_covers_are_shown_together_and_do_not_make_a_large_one():
    run(LIABILITY)
    run({**LIABILITY, "issuer": "Second Mutual", "number": "S-2", "sum": "250000.50"})
    seen = check("2026-05-01", {"kind": "public liability", "sum": 1200000, "currency": "EUR", "source": "contract, clause 12"})
    assert (seen["all_in_force"], seen["not_in_force"]) == (False, [{"kind": "public liability", "state": "below_required_sum", "source": "contract, clause 12"}])
    assert seen["required"][0]["all_short_ones_together"] == "1250000.50"


def test_what_is_missing_is_said_with_what_is_held():
    run(LIABILITY)
    seen = check("2026-05-01", "public liability", "third party liability")
    assert [row["state"] for row in seen["required"]] == ["in_force", "missing"]
    assert seen["required"][1]["kinds_held"] == ["public liability"]
    assert run({"action": "check", "party": "Nobody", "on": "2026-05-01", "required": ["x"]})["all_in_force"] is False


def test_the_list_of_what_is_required_is_the_callers_and_the_products_stands():
    run(LIABILITY)
    assert "contract, the law or the platform's terms" in refused({"action": "check", "party": "North Lifting", "on": "2026-05-01"})
    assert refused({"action": "check", "party": "North Lifting", "on": "2026-05-01", "required": []})
    ours = [{"kind": "public liability"}, {"kind": "crane licence"}]
    ask = {"action": "check", "party": "North Lifting", "on": "2026-05-01"}
    assert run(ask, required=ours)["not_in_force"][0]["kind"] == "crane licence"
    assert "required" in refused({**ask, "required": ["public liability"]}, required=ours)
    assert run(LICENCE, required=ours)["cover"]["kind"] == "crane licence"  # said for every call, and of no use to this one


# -- the register -------------------------------------------------------------------------------------------------------------

def test_a_certificate_stands_once():
    assert run(LIABILITY)["cover"]["cover_id"] == "cover-1"
    assert run(LIABILITY)["cover"]["already_registered"] is True
    assert "other content" in refused({**LIABILITY, "sum": 5})
    assert run({**LIABILITY, "kind": "goods in transit"})["cover"]["cover_id"] == "cover-2"  # one certificate, two covers


def test_a_renewal_names_the_old_one_and_the_days_between():
    run(LIABILITY)
    new = run({"action": "renew", "cover_id": "cover-1", "valid_from": "2027-01-11", "valid_to": "2027-12-31", "sum": "2000000", "currency": "EUR"})
    assert (new["cover"]["renews"], new["days_without_cover_between"], new["taken_from_the_old_one"]) == ("cover-1", 10, ["issuer", "number", "insured"])
    assert [state(on) for on in ("2026-12-31", "2027-01-10", "2027-01-11")] == ["in_force", "expired", "in_force"]
    assert "cover-2" in refused({"action": "renew", "cover_id": "cover-1", "valid_from": "2028-01-01", "valid_to": "2028-12-31"})
    # from the very day the old one ends, as insurers write it
    assert run({"action": "renew", "cover_id": "cover-2", "valid_from": "2027-12-31", "valid_to": "2028-12-31"})["days_without_cover_between"] == 0
    assert "renews nothing" in refused({"action": "renew", "cover_id": "cover-3", "valid_from": "2028-01-01", "valid_to": "2028-06-30"})


def test_a_withdrawn_cover_ends_the_day_before():
    run(LIABILITY)
    assert "reason" in refused({"action": "withdraw", "cover_id": "cover-1", "from_day": "2026-06-01"})
    run({"action": "withdraw", "cover_id": "cover-1", "from_day": "2026-06-01", "reason": "premium not paid"})
    assert [state(on) for on in ("2026-05-31", "2026-06-01", "2027-01-01")] == ["in_force", "withdrawn", "expired"]
    assert "already" in refused({"action": "withdraw", "cover_id": "cover-1", "from_day": "2026-07-01", "reason": "x"})
    assert "stands on some" in refused(LIABILITY)
    assert run({**LIABILITY, "valid_from": "2026-06-10"})["cover"]["cover_id"] == "cover-2"  # put back in force
    assert state("2026-06-10") == "in_force"


def test_what_runs_out_and_whether_its_renewal_takes_over():
    run(LIABILITY)
    run(LICENCE)
    ask = {"action": "running_out", "on": "2026-08-01"}
    assert [(row["cover_id"], row["days_left"]) for row in run({**ask, "within_days": 30})["running_out"]] == [("cover-2", 30)]
    assert run({**ask, "within_days": 29})["count"] == 0
    assert "within_days" in refused(ask)
    run({"action": "renew", "cover_id": "cover-2", "valid_from": "2026-09-01", "valid_to": "2027-08-31"})
    row = run({**ask, "within_days": 30})["running_out"][0]
    assert (row["renewed_by"], row["renewal_stands_the_day_after"]) == ("cover-3", True)


@pytest.mark.parametrize("change, says", [
    ({"valid_to": "2025-12-31"}, "before valid_from"), ({"valid_to": "31.12.2026"}, "YYYY-MM-DD"), ({"valid_to": "2026-02-30"}, "YYYY-MM-DD"), ({"valid_to": None}, "valid_to"),
    ({"currency": None}, "currency"), ({"sum": None}, "no sum"), ({"sum": "1.000.000"}, "number"), ({"sum": 0}, "above zero"), ({"issuer": " "}, "issuer"), ({"number": 1.5}, "number"),
    ({"limit": 5}, "limit"), ({"on": "2026-01-01"}, "no use for on"),
])
def test_a_certificate_that_cannot_be_read_is_refused(change, says):
    assert says in refused({**LIABILITY, **change})
    assert run({"action": "list"})["count"] == 0


@pytest.mark.parametrize("input", [None, {}, "  ", 7, {"action": "insure"}, {"action": "list", "tenant_id": "t2"}])
def test_nothing_or_nonsense_is_an_error(input):
    assert refused(input)


# -- incidents ----------------------------------------------------------------------------------------------------------------

INCIDENT = {"action": "record_incident", "incident_id": "I-1", "party": "North Lifting", "on": "2026-05-01", "what": "a load came down", "severity": "as the site calls it: B"}


def test_an_incident_keeps_the_cover_of_that_day():
    run(LIABILITY)
    made = run({**INCIDENT, "required": ["public liability", "crane licence"]})["incident"]
    assert [cover["number"] for cover in made["covers_in_force"]] == ["HM-1"]
    assert made["check"]["not_in_force"] == [{"kind": "crane licence", "state": "missing", "source": None}]
    run({"action": "withdraw", "cover_id": "cover-1", "from_day": "2026-01-01", "reason": "void from the start"})
    kept = run({"action": "incidents", "incident_id": "I-1"})["incidents"][0]
    assert kept["covers_in_force"][0]["withdrawn"] is None and state("2026-05-01") == "withdrawn"


def test_an_incident_number_is_one_incident():
    run(INCIDENT)
    assert run(INCIDENT)["already_recorded"] is True
    assert "not written over" in refused({**INCIDENT, "severity": "A"})
    assert "YYYY-MM-DD" in refused({**INCIDENT, "incident_id": "I-2", "on": "yesterday"})
    assert run({"action": "incidents"})["count"] == 1
    assert run({"action": "incidents"}, tenant_id="t2")["count"] == 0


def test_a_customer_sees_its_own_and_writers_at_once_lose_nothing():
    code = ("import sys; from block_registry.cover_check.block import run\n"
            "for i in range(8): run(tenant_id='t1', input={'action': 'register', 'party': sys.argv[1], 'kind': 'k', 'issuer': 'i', 'number': i, 'insured': 'n', 'valid_from': '2026-01-01', 'valid_to': '2026-12-31'})")
    several = [subprocess.Popen([sys.executable, "-c", code, name], cwd=ROOT) for name in ("a", "b")]
    assert [one.wait(120) for one in several] == [0, 0]
    assert run({"action": "list"})["count"] == 16
    assert (run({"action": "list", "party": "A"})["count"], run({"action": "list"}, tenant_id="t2")["count"]) == (8, 0)
    assert "no cover" in refused({"action": "withdraw", "cover_id": "cover-1", "from_day": "2026-02-01", "reason": "x"}, tenant_id="t2")
