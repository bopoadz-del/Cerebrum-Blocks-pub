"""Methods that stood in the Store as code with keywords, points and bands are teachings now: they load
together, their sums hold against a second way of working them out, and nothing points at the old code."""
from __future__ import annotations

import json
import random

import pytest

from tests.blocks.teachings import ROOT, evaluate, loaded, taught

FIELDS = ("business_documents", "selling_through_agents", "evidence_against_a_rule", "money_month")
FLOWS = [f"cash_{i}" for i in range(1, 11)]


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    return loaded(tmp_path_factory.mktemp("company"), *FIELDS)


def value_at(rate: float, outlay: float, cash: list[float]) -> float:
    return -outlay + sum(c / (1 + rate / 100) ** i for i, c in enumerate(cash, 1))


def rate_by_halving(outlay: float, cash: list[float]) -> float:
    low, high = -90.0, 900.0
    for _ in range(200):
        middle = (low + high) / 2
        low, high = (middle, high) if value_at(middle, outlay, cash) > 0 else (low, middle)
    return low


def test_the_rate_of_return_is_the_one_found_by_halving(made):
    draw = random.Random(7)
    for _ in range(25):
        outlay = draw.uniform(100, 1e6)
        cash = [draw.uniform(0, outlay) for _ in range(draw.randint(2, 10))]
        cash += [0] * (10 - len(cash))
        given = {"outlay": outlay, **dict(zip(FLOWS, cash))}
        found = evaluate(made, "business_documents_irr", {"first_guess_percent": 5, **given})
        assert found == pytest.approx(rate_by_halving(outlay, cash), abs=1e-3)
        worth = evaluate(made, "business_documents_npv", {"rate_percent": found, "cash_0": -outlay, **dict(zip(FLOWS, cash))})
        assert abs(worth) <= outlay * 1e-6


def test_a_rate_of_return_that_does_not_exist_is_refused(made):
    nothing = {name: 0 for name in FLOWS}
    with pytest.raises(Exception):  # nothing ever comes back
        evaluate(made, "business_documents_irr", {"first_guess_percent": 5, "outlay": 100, **nothing})
    with pytest.raises(Exception):  # money goes out again later: several rates may fit
        evaluate(made, "business_documents_irr", {"first_guess_percent": 5, "outlay": 100, **nothing, "cash_1": 300, "cash_2": -200})
    with pytest.raises(Exception):  # no rate, no value: none is put in
        evaluate(made, "business_documents_npv", {"cash_0": -100, **nothing})


def test_a_longer_row_of_years_goes_on_from_the_tenth(made):
    cash = [100.0 + i for i in range(15)]
    worth = evaluate(made, "business_documents_npv", {"rate_percent": 7, "cash_0": -900, **dict(zip(FLOWS, cash))})
    for period in range(11, 16):
        worth = evaluate(made, "business_documents_npv_one_more", {"so_far": worth, "cash": cash[period - 1], "rate_percent": 7, "period": period})
    assert worth == pytest.approx(value_at(7, 900, cash))


def test_what_cannot_be_is_refused(made):
    for formula, inputs in (
        ("business_documents_share_percent", {"part": 5, "whole": 0}),
        ("business_documents_ratio", {"top": 100, "bottom": -20}),
        ("selling_through_agents_commission_to_recover", {"commission_paid": 100, "months_kept": 13, "months_in_term": 12}),
        ("evidence_against_a_rule_left_open", {"applicable": 3, "met": 3, "not_met": 1}),
        ("evidence_against_a_rule_share_percent", {"part": 4, "whole": 3}),
        ("money_month_variance_percent", {"actual": 5, "plan": 0}),
        ("evidence_against_a_rule_days_between", {"earlier_year": 2026, "earlier_month": 3, "earlier_day": 5, "later_year": 2026, "later_month": 3, "later_day": 4}),
    ):
        with pytest.raises(Exception):
            evaluate(made, formula, inputs)


def test_every_method_shows_a_case_on_made_up_numbers_and_what_to_say_without_a_source():
    for field in FIELDS:
        for kernel in taught(field)["kernels"]:
            steps = " ".join(kernel["steps"])
            assert "with made-up numbers" in steps and "made up" in kernel["source"], kernel["name"]
            for example in kernel["examples"]:
                assert example["formula"].startswith(f"enterprise.{field}_"), kernel["name"]
        names = json.dumps(taught(field))
        assert not any(word in names for word in ("GN16", "GL16", "HKIA", "Basel", "MiFID", "HIPAA")), field


def test_no_list_of_the_store_names_a_block_that_is_not_there():
    here = {p.stem for p in (ROOT / "app" / "blocks").glob("*.py")} | {p.name for p in (ROOT / "app" / "blocks").iterdir() if p.is_dir()}
    named = {b["block"] for b in json.loads((ROOT / "control_delete_gate.json").read_text(encoding="utf-8"))["blocks"]}
    for shelf, key in (("virgin_domains", "editions"), ("source_packs", "packs"), ("rag_packs", "packs")):
        for entry in json.loads((ROOT / "block_store" / "shelves" / f"{shelf}.json").read_text(encoding="utf-8"))[key]:
            named |= set(entry.get("blocks") or []) | set(entry.get("recommended_with_blocks") or [])
            assert "source_kit" not in entry or (ROOT / entry["source_kit"]).is_file(), entry["id"]
    for card in (ROOT / "block_registry").glob("*/block.json"):
        named |= {r for r in json.loads(card.read_text(encoding="utf-8")).get("requires") or [] if isinstance(r, str)}
    # hal is the runtime's own layer, not a block
    assert not {n for n in named - here - {"hal"} if not (ROOT / "block_registry" / n).is_dir()}
