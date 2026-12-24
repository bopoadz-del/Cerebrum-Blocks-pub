"""The reader that spec_analyzer and construction_v2 share: every figure, grade, standard and date of a text with its whole
sentence, and nothing said of what the sentence means.

Before, both blocks said what is asked for, what is forbidden and which way a limit goes, from fixed patterns; each round of
testing found sentences that turned it round. The judgment is the reader's now.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from block_registry.spec_analyzer.kspecread import MEANING, read_facts
from tests.blocks.reader_sentences import FROM_THE_LANES, MORE

ROOT = Path(__file__).resolve().parents[2]
CODED = ("grade", "standard", "date", "code", "reference", "time of day")
#: What the earlier readers claimed, and no row may claim.
CLAIMS = {"bound", "bound_unsure", "negated", "negated_unsure", "required", "excluded", "asked_for", "obligation", "limit", "contract_value"}


def _said(row):
    if row["value"] is None:
        return "?" + row["raw"]
    words = [row["currency"], str(row["value"]), row["unit"], f"per {row['per']}" if row.get("per") else None]
    return (f"{row['kind']}: " if row["kind"] in CODED else "") + " ".join(w for w in words if w)


def _rows(out):
    return sorted(out["facts"] + out["not_read"], key=lambda r: (r["page"] or 0, r["start"]))


def _flat(text):
    return re.sub(r"\s+", " ", text).strip()


@pytest.mark.parametrize("text,expected", FROM_THE_LANES + MORE)
def test_a_sentence_gives_every_figure_and_code_with_the_whole_sentence_and_no_meaning(text, expected):
    out = read_facts(text)
    rows = _rows(out)
    assert [_said(r) for r in rows] == expected
    pages = text.split("\f")
    taken = {(r["page"] or 1, at) for r in rows for at in range(r["start"], r["end"])}
    assert not [(p, at) for p, page in enumerate(pages, 1) for at, c in enumerate(page) if c.isdigit() and (p, at) not in taken]
    for row in rows:
        assert row["meaning"] == MEANING and not CLAIMS & row.keys()
        assert _flat(row["sentence"]) in _flat(text) and row["raw"] in row["sentence"]
        assert _flat(pages[(row["page"] or 1) - 1][row["start"]:row["end"]]) == row["raw"]
    assert all(r["reason"] and r["value"] is None for r in out["not_read"]) and all(r["value"] is not None for r in out["facts"])


@pytest.mark.parametrize("text", [t for t, _e in FROM_THE_LANES + MORE if t.count(".") <= 1 and "\n" not in t and re.fullmatch(r"[^.!?]*[.!?]?", t)])
def test_the_sentence_is_the_whole_of_it(text):
    assert {r["sentence"] for r in _rows(read_facts(text))} == {_flat(text)}


@pytest.mark.parametrize("text,words", [
    ("Grade 40 bars are not to be used.", ["are not"]), ("The Contractor is prohibited from using Grade 40 bars.", ["prohibited"]),
    ("ACI 318 is withdrawn and shall not be followed.", ["withdrawn", "shall not"]), ("Concrete below C30/37 shall not be used.", ["below", "shall not"]),
    ("Do not place more than 50 m3 per day.", ["Do not", "more than", "per day"]), ("Slab thickness 200 mm, maximum slope 2 %.", ["maximum"]),
    ("Reinforcement shall not be\fGrade 40.", ["shall not"]), ("Concrete strength shall be not less than\f30 MPa.", ["shall", "not less than"]),
    ("The contract sum is USD 150 per m3.", ["per m3"]), ("Use Grade 60 bars, not Grade 80.", ["not"]), ("Grade 460 bars may be used only where approved.", ["may", "only", "where", "approved"]),
    ("Under no circumstances shall Grade 40 be used.", ["Under", "no", "shall"]), ("Walls ≥ 200 mm, SAR 45/m2.", ["≥", "per m2"]),
])
def test_the_words_that_bear_on_the_meaning_are_listed_as_written(text, words):
    assert _rows(read_facts(text))[0]["words_that_decide"] == words


def test_two_figures_of_a_range_are_two_figures_and_a_range():
    low, high = read_facts("Test after 28 to 35 days.")["facts"]
    assert (low["value"], low["unit"], low["unit_from"], high["value"], high["unit"]) == (28, "day", "the other end", 35, "day")
    assert low["together"] == high["together"] == {"as": "range", "raw": "28 to 35 days", "from": {"value": 28, "unit": "day", "currency": None},
                                                   "to": {"value": 35, "unit": "day", "currency": None}}


def test_a_multiplier_is_taken_in_only_where_it_stands_beside_its_figure():
    out = read_facts("The price is USD 4-5 million.")
    (high,), (low,) = out["facts"], out["not_read"]
    assert high["value"] == 5000000 and low["value"] is None and low["may_be"] == [4, 4000000] and low["together"]["from"]["value"] is None
    (row,) = read_facts("The price is SAR 3 million 250 thousand.")["not_read"]
    assert row["may_be"] == [3250000] and "several parts" in row["reason"]


@pytest.mark.parametrize("text,may_be", [("Backfill 1 250 m3.", [1250]), ("Pipe of 12,5 m.", [12.5]), ("EUR 1.250 are due.", [1.25, 1250]), ("Aushub 1.250 m3, 0,5 m tief", [1.25, 1250]),
                                         ("Due on 03/04/2026.", ["2026-04-03", "2026-03-04"]), ("Budget USD 3 M.", [3, 3000000])])
def test_what_can_be_read_two_ways_is_listed_with_both(text, may_be):
    assert read_facts(text)["not_read"][0]["may_be"] == may_be


@pytest.mark.parametrize("text,base,unit", [("45 tonnes of bars", 45000, "kg"), ("850 mm of wool", 0.85, "m"), ("7 N/mm2 blocks", 7000, "kPa"), ("2 weeks", 14, "day"), ("12 tons of tar", None, None)])
def test_a_figure_has_its_exact_value_in_the_base_unit_where_a_factor_gives_it(text, base, unit):
    (row,) = read_facts(text)["facts"]
    assert (row.get("base_value"), row.get("base_unit")) == (base, unit)


def test_a_strength_keeps_its_symbol():
    assert [(r["symbol"], r["value"], r["unit"]) for r in read_facts("f'c = 30 MPa; fy = 420 for all bars")["facts"]] == [("f'c", 30, "MPa"), ("fy", 420, None)]


# ── lines and pages ──────────────────────────────────────────────────────────


def test_an_item_of_a_list_keeps_the_line_that_opens_the_list():
    out = read_facts("The following shall not be used:\n(a) Grade 40 bars;\n(b) cement to ASTM C150.\nDoors are 2.1 m high.")
    a, b, c = out["facts"]
    assert a["opened_by"] == b["opened_by"] == "The following shall not be used:" and "shall not" in a["words_that_decide"] and "shall not" in b["words_that_decide"]
    assert "opened_by" not in c and c["words_that_decide"] == []


def test_a_line_that_nothing_ends_keeps_the_lines_beside_it():
    rows = read_facts("WITHDRAWN\n\nGrade 40\n\nGrade 60")["facts"]
    assert rows[0]["line_before"] == "WITHDRAWN" and "WITHDRAWN" in rows[0]["words_that_decide"] and rows[0]["line_after"] == "Grade 60"


def test_a_footer_and_a_header_do_not_part_a_sentence():
    pages = ["Part 1\nBars shall be B500B and shall not be\nPage 1 of 3", "Works specification\nheated above 600 °C.\nCover is 40 mm.\nPage 2 of 3", "Works specification\nThe end.\nPage 3 of 3"]
    rows = {r["raw"]: r for r in read_facts(pages)["facts"]}
    whole = "Bars shall be B500B and shall not be heated above 600 °C."
    assert rows["B500B"]["sentence"] == rows["600 °C"]["sentence"] == whole and (rows["B500B"]["page"], rows["600 °C"]["page"]) == (1, 2)
    assert pages[1][rows["600 °C"]["start"]:rows["600 °C"]["end"]] == "600 °C" and rows["Page 2"]["sentence"] == "Page 2 of 3"


def test_a_line_of_a_page_edge_that_can_belong_to_a_sentence_is_never_taken_out():
    out = read_facts(["Walls are of blocks that shall not be", "Grade 40 bars or less.\nMore.\nBars shall not be", "Grade 40 bars or less.\nMore."])
    assert all("shall not be Grade 40" in r["sentence"] for r in out["facts"] if r["kind"] == "grade")


def test_a_table_gives_each_row_its_line_and_the_line_above():
    rows = read_facts("| Bar | Dia |\n| T1 | 20 mm |\n| T2 | 25 mm |")["facts"]
    assert [(r["value"], r["sentence"]) for r in rows if r["unit"]] == [(20, "| T1 | 20 mm |"), (25, "| T2 | 25 mm |")]
    assert rows[0]["line_before"] == "| Bar | Dia |"
    cells = read_facts("Cement\n350\nkg/m3\nSlump\n75 mm")["facts"]
    assert [(r["value"], r["unit"], r["line_before"]) for r in cells] == [(350, "kg/m3", "Cement"), (75, "mm", "Slump")]


def test_a_sentence_that_never_ends_is_given_in_parts_and_says_so():
    rows = read_facts("12 m3 of soil and " * 15000)["facts"]
    assert len(rows) == 15000 and {(r["value"], r["unit"]) for r in rows} == {(12, "m3")}
    assert all(r["sentence_is_a_part"] and "12 m3" in r["sentence"] for r in rows)


@pytest.mark.parametrize("row", ["1 ", "5 m x ", "1 111 ", "1\u00a0111\u00a0", "one ", "1,111,", "\n", "not more than 5 m ", "Grade 60 ", "ASTM A615, ", "waterproof   ", "1\n", "a\f1\n", "5-", "SAR 5 million ",
                                 "Concrete shall be C30 to ACI 318. "])
def test_the_time_grows_in_line_with_the_text(row):
    def seconds(letters):
        began = time.perf_counter()
        read_facts((row * letters)[:letters] + " 7 m of pipe")
        return time.perf_counter() - began

    seconds(1000)
    short, long = seconds(8_000), seconds(48_000)
    assert long < 40 and long < max(1.0, 18 * short)  # 6 times the text; the square would be 36 times


@pytest.mark.parametrize("given,error", [("", ValueError), (" \n\f ", ValueError), ([], ValueError), (5, TypeError), ([5], TypeError), (None, TypeError)])
def test_nothing_and_what_is_no_text_are_refused(given, error):
    with pytest.raises(error):
        read_facts(given)


SHARED = ("codes.py", "deciding.py", "facts.py", "figures.py", "numbers.py", "sentences.py", "units.py")


@pytest.mark.parametrize("name", SHARED)
def test_both_blocks_carry_the_same_reader(name):
    """Each block is copied alone, so each holds its own copy; the two never drift apart."""
    assert (ROOT / "block_registry/spec_analyzer/kspecread" / name).read_bytes() == (ROOT / "block_registry/construction_v2/ksitetext" / name).read_bytes()
