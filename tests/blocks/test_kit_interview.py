"""The question sheets of September 2026 are a record, not a script.

The owner's point was to teach the model how to ask, not to hand it a list to choose from.
So the sheets stay where they are, no code reads them, and no teaching carries them.
"""
from __future__ import annotations

import re

import pytest

from tests.blocks.teachings import FIELDS, ROOT, taught

SHEETS = ROOT / "docs" / "kit_questions"
#: One line of a sheet: a dot, a number or none, a mark or none, the question.
QUESTION = re.compile(r"^·\s*(?:[A-Za-z]{0,2}\.?\d+(?:\.\d+)+\s+)?(?:\[(?:GATE|GAP)\]\s*)?(.+)$", re.M)


def questions(sheet_text: str) -> list[str]:
    return [m.group(1).strip() for m in QUESTION.finditer(sheet_text)]


def copied(teaching: dict, asked: list[str], run: int = 8) -> list[str]:
    """The questions of a sheet that a teaching repeats: ``run`` words in a row are a copy."""
    def words(text):
        return re.findall(r"[a-z0-9]+", text.lower())

    said = words(" . ".join(s for k in teaching["kernels"] for s in [k["purpose"], k["when_to_use"], *k["steps"]]))
    runs = {tuple(said[i:i + run]) for i in range(len(said) - run + 1)}
    return [q for q in asked if (w := words(q)) and any(tuple(w[i:i + run]) in runs for i in range(len(w) - run + 1))]


def test_the_sheets_are_kept_whole_and_say_what_they_are():
    sheets = sorted(p for p in SHEETS.glob("*.md") if p.name != "README.md")
    assert len(sheets) == 15
    assert sum(len(questions(p.read_text(encoding="utf-8"))) for p in sheets) == 981  # the old importer made 994 of them
    readme = " ".join((SHEETS / "README.md").read_text(encoding="utf-8").split())
    assert "record" in readme and "used by nothing" in readme and "not a script" in readme


def test_no_code_reads_the_sheets_or_a_list_made_from_them():
    for folder in ("app", "scripts", "block_registry", "block_store", "domain_packs"):
        assert not list((ROOT / folder).rglob("questions.yaml")), folder
        for path in (ROOT / folder).rglob("*.py"):
            assert "kit_questions" not in path.read_text(encoding="utf-8", errors="replace"), path


@pytest.mark.parametrize("field", ["dental", "aesthetic"])
def test_the_teaching_repeats_no_question_of_its_sheet(field):
    asked = questions((SHEETS / f"{field}.md").read_text(encoding="utf-8"))
    assert len(asked) > 60
    assert copied(taught(field), asked) == []


@pytest.mark.parametrize("field", FIELDS)
def test_no_teaching_carries_the_sheets_marks(field):
    text = " ".join(s for k in taught(field)["kernels"] for s in k["steps"])
    assert not re.search(r"\[?GATE\]|\[?GAP\]|[Ff]ive things you'd ask", text)


def test_a_copied_question_is_seen():
    asked = questions("· 1.2 [GATE] Who checks the emergency kit, how often, where recorded, and what follows then.\n· 1.3 [GAP] Short one.")
    assert len(asked) == 2
    with_it = {"kernels": [{"purpose": "", "when_to_use": "", "steps": ["Ask: who checks the emergency kit, how often, where recorded?"]}]}
    without = {"kernels": [{"purpose": "", "when_to_use": "", "steps": ["Read the last check record of the kit."]}]}
    assert copied(with_it, asked) == asked[:1] and copied(without, asked) == []
