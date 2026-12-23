"""drawing_qto reads two full sheets of the kind that comes from a design office: a title block along the foot, notes,
match lines and a hundred tags. How each part is read is tested in tests/blocks/test_drawing_qto_measure.py and
test_drawing_qto_sheet_text.py.

- synthetic_tm_detail.pdf: a detail sheet with match lines that point to other sheets.
- synthetic_tm_keyplan.pdf: a key plan, densest in tags.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.blocks.drawing_qto import DrawingQTOBlock

FIXTURES = Path(__file__).parent / "fixtures"
PRIMARY = FIXTURES / "synthetic_tm_detail.pdf"
KEYPLAN = FIXTURES / "synthetic_tm_keyplan.pdf"


@pytest.fixture(scope="module")
async def primary_result():
    block = DrawingQTOBlock()
    return await block.process({"file_path": str(PRIMARY)}, {})


@pytest.fixture(scope="module")
async def keyplan_result():
    block = DrawingQTOBlock()
    return await block.process({"file_path": str(KEYPLAN)}, {})


async def test_process_returns_expected_shape(primary_result):
    r = primary_result
    assert isinstance(r, dict)
    assert "text" in r, "missing 'text' (chunk-ready string)"
    assert "drawing" in r, "missing 'drawing' namespace"
    assert "errors" in r, "missing 'errors' array"
    assert "status" in r, "missing 'status'"
    assert isinstance(r["drawing"], dict)
    assert isinstance(r["errors"], list)


async def test_drawing_number_extracted_not_fallback(primary_result):
    drawing = primary_result["drawing"]
    dn = drawing.get("drawing_number") or ""
    assert dn, "drawing_number not extracted"
    assert "drawing_number_fallback_to_filename" not in (
        primary_result.get("errors") or []
    ), f"fell back to filename: {dn}"
    # Must include the FRM-style discipline-section-sequence shape
    assert re.search(r"[A-Z]{2,}-[A-Z]{2,}-\d+", dn), \
        f"drawing_number does not match FRM-style pattern: {dn!r}"
    # Must not be the filename stem
    assert dn != PRIMARY.stem, f"drawing_number equals filename: {dn}"


async def test_notes_present_and_meaningful(primary_result):
    drawing = primary_result["drawing"]
    notes = drawing.get("notes") or []
    assert len(notes) >= 1, f"no notes extracted; got {notes!r}"
    word_count = sum(len(n.split()) for n in notes)
    assert word_count > 10, \
        f"notes word count {word_count} <= 10; notes={notes!r}"


async def test_raw_chunk_has_no_cad_tag_patterns(primary_result):
    text = primary_result["text"] or ""
    # Spec: drop pure CAD tag patterns
    assert re.search(r"\bDE\d+-[A-Z]+-\d+\b", text) is None, \
        f"raw chunk contains DE-style CAD tag: {text[:500]!r}"
    # No run of >3 identical adjacent tokens
    tokens = text.split()
    for i in range(len(tokens) - 3):
        if tokens[i] == tokens[i + 1] == tokens[i + 2] == tokens[i + 3]:
            pytest.fail(
                f"repeated-token run found: {tokens[i]!r} x4+ at pos {i}"
            )


async def test_cross_refs_parsed(primary_result):
    drawing = primary_result["drawing"]
    refs = drawing.get("cross_refs") or []
    assert len(refs) >= 1, f"no cross_refs extracted; got {refs!r}"
    types = {r.get("ref_type") for r in refs}
    assert types & {"match_line", "continuation", "reference"}, \
        f"no recognized ref_type; got {types!r}"


async def test_cad_tags_filtered_count_nonzero(keyplan_result):
    """The key plan is the densest CAD-tag soup in the pilot."""
    drawing = keyplan_result["drawing"]
    filtered = drawing.get("cad_tags_filtered_count") or 0
    assert filtered >= 100, \
        f"cad_tags_filtered_count={filtered}, expected >=100 on key plan"


# --- Phase 1.5 fix-list regression guards ----------------------------------

def _normalize_alnum(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


async def test_drawing_title_not_equal_to_drawing_number(primary_result):
    """Bug 1: drawing_title must not be the drawing_number (or a clustering
    artifact of it). Compare after stripping non-alphanumerics."""
    drawing = primary_result["drawing"]
    title = drawing.get("drawing_title")
    dn = drawing.get("drawing_number") or ""
    if title is None:
        # Spec allows None when no real title found.
        return
    norm_title = _normalize_alnum(title)
    norm_dn = _normalize_alnum(dn)
    assert norm_title != norm_dn, (
        f"drawing_title equals drawing_number after normalization: "
        f"title={title!r} dn={dn!r}"
    )
    # And must not contain a 12+ char substring of the drawing_number.
    if norm_dn and len(norm_dn) >= 12:
        for i in range(len(norm_dn) - 11):
            window = norm_dn[i:i + 12]
            assert window not in norm_title, (
                f"drawing_title contains 12-char window of drawing_number: "
                f"window={window!r} title={title!r}"
            )


async def test_cross_refs_match_line_detected(primary_result):
    """Bug 3: TM fixture has multiple 'MATCH LINE : FOR REFERENCE REFER TO
    SHEET NO : N' callouts and must produce >= 1 cross_ref whose raw text
    contains 'MATCH LINE' (case-insensitive)."""
    drawing = primary_result["drawing"]
    refs = drawing.get("cross_refs") or []
    match_line_refs = [
        r for r in refs
        if "MATCH LINE" in (r.get("raw") or "").upper()
    ]
    assert len(match_line_refs) >= 1, (
        f"no MATCH LINE cross_ref detected; got {refs!r}"
    )


async def test_cross_refs_deduplicated(primary_result):
    """Bug 3: cross_refs must be deduplicated by (ref_type, target_drawing)."""
    drawing = primary_result["drawing"]
    refs = drawing.get("cross_refs") or []
    seen = set()
    for r in refs:
        key = (r.get("ref_type"), r.get("target_drawing"))
        assert key not in seen, (
            f"duplicate (ref_type, target_drawing) tuple {key!r} in cross_refs"
        )
        seen.add(key)


async def test_drawing_title_not_cross_ref_callout(primary_result):
    """Bug 1.5b: drawing_title must not be a cross-ref callout like
    'MATCH LINE : FOR REFERENCE REFER TO SHEET NO : N'. On TM detail
    sheets the longest text cluster is a match-line label; it must be
    rejected as a title candidate."""
    drawing = primary_result["drawing"]
    title = (drawing.get("drawing_title") or "").upper()
    if not title:
        return
    bad_patterns = [
        r"\bMATCH\s*LINE\b",
        r"\bCONT(?:INUED|D|\.)?\s*ON\b",
        r"\bSEE\s+DWG\b",
        r"\bREF(?:ER|\.)?[^\n]{0,40}?\b(?:SHEET|DWG|DRAWING)\b",
    ]
    for pat in bad_patterns:
        assert not re.search(pat, title), (
            f"drawing_title is a cross-ref callout matching {pat!r}: "
            f"title={drawing.get('drawing_title')!r}"
        )


async def test_a_discipline_code_is_not_explained_without_the_projects_own_list(primary_result):
    """The number holds "TM". What a code means is one project's numbering, so it is asked for, not known."""
    assert primary_result["drawing"]["discipline"] is None
    named = await DrawingQTOBlock().process({"file_path": str(PRIMARY)}, {"discipline_codes": {"TM": "Traffic Management"}})
    assert named["drawing"]["discipline"] == "Traffic Management"


async def test_a_sheet_that_names_another_sheet_beside_its_own_number_gives_both(tmp_path):
    """Its own number stands at the foot, another sheet's in the column at the side. Neither has a label, so neither is
    called the number; the caller sees both, or names the pattern of the project's numbers."""
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=1000, height=700)
    for x, y, text in ((100, 650, "ZED-LI-200-1100"), (820, 100, "ZED-LI-600-0002"), (820, 200, "CHECKED BY: AB"), (820, 250, "DATE: 01/01/24"),
                       (820, 350, "SCALE: 1:100"), (820, 400, "PROJECT: FOO")):
        page.insert_text((x, y), text, fontsize=8)
    doc.save(tmp_path / "s.pdf")
    doc.close()
    block = DrawingQTOBlock()
    out = await block.process({"file_path": str(tmp_path / "s.pdf")}, {"action": "title_block"})
    assert out["drawing_number"] is None and out["scale"] == "1:100"
    assert set(out["drawing_number_candidates"]) == {"ZED-LI-200-1100", "ZED-LI-600-0002"}
    out = await block.process({"file_path": str(tmp_path / "s.pdf")}, {"action": "title_block", "number_pattern": "ZED-LI-2.*"})
    assert out["drawing_number"] == "ZED-LI-200-1100"
