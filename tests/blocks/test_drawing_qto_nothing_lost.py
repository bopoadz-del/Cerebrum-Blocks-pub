"""drawing_qto: nothing that is written on a sheet vanishes, and nothing of another sheet is taken for this one's.

Found by a lane that read real drawings: notes beside the title block were gone while the answer said success, and a sheet
was given the number of the sheet its note pointed to. Every sheet here is made; all names are invented."""

from __future__ import annotations

import asyncio
import json
from collections import Counter

import pytest

from app.blocks.drawing_qto import DrawingQTOBlock
from block_registry.drawing_qto.drawtakeoff import scan

fitz = pytest.importorskip("fitz")
W, H = 842.0, 595.0


def ask(path, **settings):
    out = asyncio.run(DrawingQTOBlock().process(None, {**settings, "file_path": str(path)}))
    json.dumps(out)
    return out


@pytest.fixture()
def sheet(tmp_path):
    def make(draw, name="sheet.pdf", turned=0, size=(W, H)):
        doc = fitz.open()
        page = doc.new_page(width=size[0], height=size[1])
        draw(page)
        page.set_rotation(turned)
        doc.save(tmp_path / name)
        doc.close()
        return tmp_path / name
    return make


def put(page, *texts):
    for x, y, text, size in texts:
        page.insert_text((x, y), text, fontsize=size)


def centred(page, x, y, text, size):
    page.insert_text((x - fitz.get_text_length(text, fontsize=size) / 2, y), text, fontsize=size)


def boxes(page, *cells):
    for cell in cells:
        page.draw_rect(fitz.Rect(*cell))


def _key(text):
    return "".join(text.split()).upper()


def _said(out):
    """How often each text of the answer is in it, as the sheet writes it."""
    d = out["drawing"]
    said = [*d["notes"], *d["dimensions"], *d["positions"], *d["title_block_texts"], *d["labels_without_value"], *d["unsure_texts"]]
    for held in ("tags", "short_texts"):
        said += [t for t, n in d[held].items() for _ in range(n)]
    said += [t for t, n in d["notes_repeated"].items() for _ in range(n)]
    said += [label for labels in d["labels"].values() for label in labels]
    said += [d[f] for f in d["labels"] if d.get(f)]
    for label, value in d["other_fields"].items():
        said += [label, *(value if isinstance(value, list) else [value])]
    said += [cell for t in out["tables"] for row in (t["header"], *t["rows"]) for cell in row if cell]
    return Counter(_key(s).rstrip(":") for s in said)


NOTES = ["GENERAL NOTES", "1. ALL LEVELS ARE IN METRES.", "2. SAFE BEARING CAPACITY: 150 KPA.", "3. FILL OVER-DIG WITH MASS CONCRETE.",
         "4. CONCRETE IS GRADE C40.", "5. COVER IS 50 MM.", "6. LAPS ARE 45 DIAMETERS.", "7. BLINDING IS 75 MM.", "8. BACKFILL IN 200 MM LAYERS.", "9. CURE FOR SEVEN DAYS.",
         "10. TEST CUBES EVERY 25 M3.", "11. CHAMFER ALL EDGES 25 MM.", "12. PIPES ARE SLEEVED.", "13. WATERSTOPS ARE CONTINUOUS.", "14. NO WORK BELOW 5 DEGREES."]


def side_strip(page):
    """Fifteen lines of notes down the right strip and a title block without a ruled line under them."""
    put(page, *((690, 60 + 13 * i, t, 6) for i, t in enumerate(NOTES)))
    put(page, (690, 480, "DRAWING NO: HS-0907", 7), (690, 500, "SCALE: 1:50", 7), (690, 520, "REV: B2", 7), (100, 300, "2400", 5))


def ruled_strip(page):
    """The same notes in a ruled box over a ruled title block, as most offices plot it."""
    boxes(page, (672, 20, 838, 300), (672, 300, 838, 360), (672, 360, 755, 400), (755, 360, 838, 400), (672, 400, 838, 440))
    put(page, *((680, 40 + 13 * i, t, 6) for i, t in enumerate(NOTES)))
    put(page, (676, 310, "DRAWING TITLE:", 5), (676, 370, "SCALE:", 5), (690, 388, "1:100 @ A1", 8), (759, 370, "REV", 5), (790, 390, "04", 10), (676, 410, "DRAWING NUMBER:", 5), (690, 430, "QT-ST-0042", 9))
    centred(page, 755, 330, "OUTFALL", 11)
    centred(page, 755, 345, "PLAN AND SECTION", 11)


def foot_note(page):
    """A note at the foot on the left, and the title block at the foot on the right."""
    put(page, (40, 560, "NOTE: PILES TO BE TESTED BEFORE CAPPING.", 7), (40, 572, "PILE TOLERANCE 75 MM IN PLAN.", 7), (600, 540, "DRAWING NO: P-77", 7), (600, 552, "SCALE: 1:200", 7),
        (600, 564, "DATE: 02/03/2026", 7), (300, 200, "D-101", 6), (320, 230, "D-101", 6), (300, 260, "NB", 6))


@pytest.mark.parametrize("turned", [0, 90])
@pytest.mark.parametrize("draw,number,wanted", [
    (side_strip, "HS-0907", NOTES), (ruled_strip, "QT-ST-0042", NOTES),
    (foot_note, "P-77", ["NOTE: PILES TO BE TESTED BEFORE CAPPING.", "PILE TOLERANCE 75 MM IN PLAN."]),
])
def test_the_notes_beside_a_title_block_are_kept(sheet, draw, number, wanted, turned):
    drawing = ask(sheet(draw, turned=turned))["drawing"]
    assert drawing["drawing_number"] == number
    assert [n for n in drawing["notes"] if n in wanted] == wanted


def schedule(page):
    """A bar schedule beside a wordy title block, words up the side, a slanting word and a review of every kind of text."""
    rows = [["BAR MARK", "DIAMETER", "QTY"], ["B1", "16", "48"], ["B2", "20", "24"]]
    boxes(page, *((40 + 110 * j, 40 + 40 * i, 150 + 110 * j, 80 + 40 * i) for i in range(3) for j in range(3)))
    put(page, *((45 + 110 * j, 65 + 40 * i, cell, 9) for i, row in enumerate(rows) for j, cell in enumerate(row)))
    page.insert_text((30, 500), "FILE Q:/OUTFALL/0042.DWG", fontsize=5, rotate=90)
    page.insert_text((300, 400), "FLOW", fontsize=9, morph=(fitz.Point(300, 400), fitz.Matrix(30)))
    boxes(page, (600, 440, 720, 480), (720, 440, 838, 480), (600, 480, 838, 520), (600, 520, 838, 560))
    put(page, (603, 450, "PACKAGE:", 5), (620, 470, "WORKS 2", 8), (723, 450, "SUBCONSULTANT:", 5), (603, 490, "DRAWING NO.", 5), (620, 510, "Z-0042", 9), (603, 530, "CLIENT", 5),
        (620, 542, "FENWICK WATER", 8), (620, 553, "12 QUAY STREET", 6), (400, 300, "0+125.500", 7), (400, 330, "6000", 7), (400, 350, "A", 7), (400, 370, "SECTION A-A", 7), (420, 390, "SECTION A-A", 7))


@pytest.mark.parametrize("draw", [side_strip, ruled_strip, foot_note, schedule])
def test_every_text_of_the_sheet_is_in_the_answer_as_often_as_on_the_sheet(sheet, draw):
    path = sheet(draw)
    written = [s["text"] for b in fitz.open(path)[0].get_text("dict")["blocks"] for line in b["lines"] for s in line["spans"]]
    out = ask(path)
    said = _said(out)
    for text, n in Counter(_key(t).rstrip(":") for t in written).items():
        whole = said[text] or sum(m for t, m in said.items() if text in t or (":" in text and all(p in said for p in text.split(":", 1))))
        assert whole >= n, (text, said)
        if len(text) > 4 and ":" not in text:  # and in one place only
            assert sum(1 for t in said if text in t) == 1, (text, said)
    assert out["errors"] == []


def test_a_schedule_is_a_table_and_its_cells_are_nowhere_else(sheet):
    out = ask(sheet(schedule))
    assert [(t["header"], t["rows"]) for t in out["tables"]] == [(["BAR MARK", "DIAMETER", "QTY"], [["B1", "16", "48"], ["B2", "20", "24"]])]
    drawing = out["drawing"]
    assert drawing["other_fields"] == {"PACKAGE": "WORKS 2"} and drawing["labels_without_value"] == ["SUBCONSULTANT:"] and drawing["client"] == "FENWICK WATER"
    assert drawing["title_block_texts"] == ["12 QUAY STREET"] and drawing["short_texts"] == {"A": 1} and drawing["notes_repeated"] == {"SECTION A-A": 1}


# ---------- whose number it is ----------
@pytest.mark.parametrize("lines", [
    ["2. FOR THE LAYOUT OF THE CULVERT REFER TO", "DRAWING NO. QT-CV-410-77120."],
    ["LEVELS OF THE CHANNEL ARE SHOWN ON", "DRG NO: QT-CV-410-77120 AND ARE NOT REPEATED"],
])
@pytest.mark.parametrize("own", ["QT-CV-520-77340", None])
def test_a_number_that_a_note_points_to_is_not_the_sheets_own(sheet, lines, own):
    def draw(page):
        put(page, *((640, 200 + 8 * i, t, 6) for i, t in enumerate(lines)))
        put(page, (690, 500, "SCALE: 1:50", 7), (690, 515, "REV: A", 7), *([(690, 530, f"DRAWING NO: {own}", 7)] if own else []))

    for settings in ({}, {"number_pattern": r"QT-[A-Z]{2}-\d{3}-\d{5}"}):
        drawing = ask(sheet(draw), **settings)["drawing"]
        assert drawing["drawing_number"] == own, settings
        assert [(r["ref_type"], r["target_drawing"]) for r in drawing["cross_refs"]] == [("reference", "QT-CV-410-77120")]
        assert "QT-CV-410-77120" not in drawing["drawing_number_candidates"] and all(t in drawing["notes"] for t in lines)


def test_a_list_of_reference_drawings_gives_no_number_and_two_labels_are_both_shown(sheet):
    def listed(page):
        boxes(page, (640, 300, 740, 320), (740, 300, 838, 320), (640, 320, 740, 340), (740, 320, 838, 340), (640, 340, 740, 360), (740, 340, 838, 360))
        put(page, (645, 313, "DRAWING NO.", 6), (745, 313, "DRAWING TITLE", 6), (645, 333, "K-1", 6), (745, 333, "SETTING OUT", 6), (645, 353, "K-2", 6), (745, 353, "LONG SECTION", 6))
        put(page, (690, 500, "SCALE: 1:50", 7), (690, 515, "REV: A", 7))

    drawing = ask(sheet(listed))["drawing"]
    assert drawing["drawing_number"] is None and drawing["revision"] == "A"
    two = ask(sheet(lambda page: put(page, (690, 500, "DRAWING NO: C-1", 7), (690, 515, "DRG NO: J-9", 7), (690, 530, "REV: A", 7))))["drawing"]
    assert two["drawing_number"] is None and two["other_values"]["drawing_number"] == ["C-1", "J-9"]


@pytest.mark.parametrize("lines,number,place", [
    (["SHEET NO: 3 OF 12", "DRAWING NO: A-101"], "A-101", "3 OF 12"), (["DRAWING NO: A-101", "SHEET NO: 3 OF 12"], "A-101", "3 OF 12"),
    (["DRAWING NO: A-101", "SHEET: 3 OF 12"], "A-101", "3 OF 12"), (["SHEET NO. S-4.1", "SCALE: 1:5"], "S-4.1", None), (["SHEET NO. 7", "DWG NO. 88-B"], "88-B", "7"),
])
def test_the_number_of_the_drawing_and_the_number_of_the_sheet_are_told_apart(sheet, lines, number, place):
    path = sheet(lambda page: put(page, *((640, 500 + 20 * i, t, 7) for i, t in enumerate(lines))))
    out = ask(path, action="title_block")
    assert (out["drawing_number"], out["sheet_number"]) == (number, place)


@pytest.mark.parametrize("text,targets", [
    ("SEE SHEETS A-101 AND A-102", ["A-101", "A-102"]), ("SEE DWG B-201, B-202 AND B-203", ["B-201", "B-202", "B-203"]), ("REFER TO DRAWINGS C-301 & C-302", ["C-301", "C-302"]),
    ("REFER TO DRG. NO. H-801", ["H-801"]), ("REFER DRG H-802", ["H-802"]), ("SEE DETAIL 5 ON SHEET S-301", ["S-301"]), ("READ WITH STRUCTURAL DRAWINGS S-1 TO S-9", ["S-1", "S-9"]),
    ("AS SHOWN ON DRAWING QT-DWG-ST-7", ["QT-DWG-ST-7"]), ("PLYWOOD SHEETS 12 MM THICK", []), ("DO NOT SCALE FROM THE DRAWINGS. 3 COPIES", []), ("SEE DRAWING 100 MM", []),
    # pairs and ranges: a range gives its two ends
    ("SEE DRAWINGS E-101 / E-102", ["E-101", "E-102"]), ("SEE DWG M-7/M-8 FOR PUMPS", ["M-7", "M-8"]), ("REFER TO DRAWINGS A-101 THRU A-104", ["A-101", "A-104"]),
    ("SEE SHEETS S-101 - S-104", ["S-101", "S-104"]), ("SEE DWGS QT-CV-410 - QT-CV-418", ["QT-CV-410", "QT-CV-418"]), ("SEE DRAWING MVP/ST/0042", ["MVP/ST/0042"]),
    ("SEE DRAWINGS A-101..A-103", ["A-101", "A-103"]), ("REFER TO DRAWINGS M-7 ... M-9 FOR PUMPS", ["M-7", "M-9"]), ("SEE DWG A-101.. 2ND FLOOR", ["A-101"]),
    ("SEE DRAWING A-101 - 2ND FLOOR", ["A-101"]), ("SEE SHEET 5 / 7", ["5"]),
    # a detail over its sheet, and a number with no word before it that says it is a drawing's
    ("SEE DETAIL 5/A-501", ["A-501"]), ("DETAILS 2/S-301 AND 3/S-302", ["S-301", "S-302"]), ("SECTION B/S-210", ["S-210"]), ("SEE 12/K-7.02", ["K-7.02"]),
    ("SEE A-601 FOR SCHEDULE", ["A-601"]), ("REFER TO E-201 THRU E-209 AND P-101", ["E-201", "E-209", "P-101"]), ("FOR CONTINUATION SEE P-101", ["P-101"]), ("CONTINUED ON H204", ["H204"]),
    # none of these is a sheet
    ("REFER TO BS-8110 FOR COVER", []), ("SEE ACI-318", []), ("SEE NOTE 5", []), ("SEE M20 BOLTS", []), ("SEE DETAIL 3/4", []), ("SECTION 1/20", []), ("RUNS 2400 / 2500", []),
])
def test_every_sheet_a_note_points_to_is_a_reference(sheet, text, targets):
    """A pair or a range gave its first sheet only, and a detail or a number without the word DRAWING none."""
    drawing = ask(sheet(lambda page: put(page, (60, 100, text, 8))))["drawing"]
    assert [r["target_drawing"] for r in drawing["cross_refs"]] == targets and drawing["notes"] == [text]


def test_a_reference_says_what_told_it(sheet):
    lines = ["SEE DRAWINGS S-1 THRU S-4", "SEE DETAIL 5/A-501", "SEE A-601 FOR SCHEDULE", "FOR CONTINUATION SEE P-101"]
    refs = ask(sheet(lambda page: put(page, *((60, 100 + 40 * i, t, 8) for i, t in enumerate(lines)))))["drawing"]["cross_refs"]
    assert [(r["ref_type"], r["target_drawing"], r["raw"]) for r in refs] == [
        ("reference", "S-1", "SEE DRAWINGS S-1 THRU S-4"), ("reference", "S-4", "SEE DRAWINGS S-1 THRU S-4"), ("detail", "A-501", "DETAIL 5/A-501"),
        ("number", "A-601", "SEE A-601"), ("continuation", "P-101", "CONTINUATION SEE P-101")]


@pytest.mark.parametrize("lines,number,sheet_number,others", [
    (["PLAN NO: P-77/3", "REV: A"], "P-77/3", None, {}), (["DOCUMENT NO: QX-00-DR-0042", "REV: A"], "QX-00-DR-0042", None, {}), (["DOC. NUMBER QX-7", "REV: A"], "QX-7", None, {}),
    (["SHEET: A-101", "REV: A"], "A-101", None, {}), (["SHEET: S4.1", "SCALE: 1:5"], "S4.1", None, {}), (["SHEET: 4", "REV: A"], None, "4", {}),
    # the drawing's own label goes first, and the other number stands beside it
    (["DOCUMENT NO: QX-00-DR-0042", "DRAWING NO: A-101"], "A-101", None, {"document_number": ["QX-00-DR-0042"]}),
    (["DRAWING NO: A-101", "PLAN NO: P-9"], "A-101", None, {"document_number": ["P-9"]}), (["PLAN NO: P-9", "SHEET: 2 OF 3"], "P-9", "2 OF 3", {}),
    (["PLAN NO: P-9", "DOCUMENT NO: Q-8"], None, None, {"drawing_number": ["P-9", "Q-8"]}),
])
def test_the_drawings_number_is_read_by_the_other_words_offices_put_before_it(sheet, lines, number, sheet_number, others):
    path = sheet(lambda page: put(page, *((640, 500 + 20 * i, t, 7) for i, t in enumerate(lines))))
    for out in (ask(path)["drawing"], ask(path, action="title_block")):
        assert (out["drawing_number"], out["sheet_number"], out["other_values"]) == (number, sheet_number, others)


def test_a_sheet_that_a_key_plan_names_is_not_this_one(sheet):
    """SHEET and a number with no colon points at another sheet."""
    drawing = ask(sheet(lambda page: put(page, (640, 500, "SHEET A-102", 7), (640, 530, "SCALE: 1:50", 7), (640, 550, "REV: A", 7))))["drawing"]
    assert drawing["sources"].get("drawing_number") != "label"


# ---------- a heavy sheet ----------
def _heavy(page, size):
    """More drawing instructions than a page that is measured may have: strokes of a hatch, none of them a side of a cell."""
    strokes = "".join(f"{100 + i % 400} {200 + i % 250} m {103 + i % 400} {202 + i % 250} l S\n" for i in range(1000))
    xref = page.parent.get_new_xref()
    page.parent.update_object(xref, "<<>>")
    page.parent.update_stream(xref, (strokes * (size // len(strokes) + 1)).encode())
    page.parent.xref_set_key(page.xref, "Contents", f"[{' '.join(f'{x} 0 R' for x in (*page.get_contents(), xref))}]")


def _ruled_title(lines):
    def draw(page):
        boxes(page, (600, 400, 800, 480), (600, 480, 700, 510), (700, 480, 800, 510), (600, 510, 800, 540))
        put(page, (604, 408, "TITLE", 5), *((604 + 14 * i, 424 + 22 * i, t, 9) for i, t in enumerate(lines)), (604, 488, "REV", 5), (640, 502, "C", 9), (704, 488, "SCALE", 5),
            (740, 502, "1:50", 9), (604, 518, "DRAWING NO", 5), (660, 532, "K-204", 9), (60, 100, "ALL CONCRETE TO BE GRADE C40 UNLESS NOTED", 8))
    return draw


TITLES = [["PUMP HOUSE", "GROUND FLOOR", "SETTING OUT"], ["CULVERT", "HEADWALL AND APRON DETAILS"]]


@pytest.mark.parametrize("lines", TITLES)
def test_a_heavy_sheet_has_its_whole_title_block_from_both_actions(sheet, lines):
    """Over 8 MB of drawing instructions the ruled lines were not read, and lines of the title went without a word."""
    def draw(page):
        _ruled_title(lines)(page)
        _heavy(page, 8_200_000)

    path = sheet(draw)
    block, whole = ask(path, action="title_block"), ask(path)
    for out in (block, whole["drawing"]):
        assert (out["drawing_title"], out["revision"], out["scale"], out["drawing_number"]) == (" ".join(lines), "C", "1:50", "K-204")
    assert "too many to look for ruled tables" in block["not_read"] and "were not looked at" not in block["not_read"]
    assert whole["errors"] == [f"page 1: {block['not_read']}"]


@pytest.mark.parametrize("mark", ["DR-1101", "WN-2204-B"])
def test_a_number_in_a_schedule_is_no_candidate_for_either_action(sheet, mark):
    """title_block did not look for tables, so a door in one stood beside the sheet's own number and neither was given."""
    def draw(page):
        cells = [(x, y, x + 60, y + 20) for y in (100, 120, 140) for x in (700, 760)]
        boxes(page, *cells)
        put(page, *((c[0] + 4, c[1] + 13, t, 6) for c, t in zip(cells, ("DOOR", "WIDTH", mark, "900", "TYPE B", "1200"))))
        put(page, (690, 540, "K-2044", 9), (690, 555, "SCALE: 1:50", 7), (690, 570, "REV: A", 7))

    path = sheet(draw)
    block, drawing = ask(path, action="title_block"), ask(path)["drawing"]
    assert block["drawing_number"] == drawing["drawing_number"] == "K-2044" and block["drawing_number_candidates"] == drawing["drawing_number_candidates"] == ["K-2044"]


@pytest.mark.parametrize("limit,said", [(("MOST_RULE_BYTES", 400), "Give a higher max_page_bytes"), (("MOST_RULES", 5), "It has more than 5 level and upright lines")])
def test_ruled_lines_that_were_not_looked_at_are_named_alike_by_both_actions(sheet, monkeypatch, limit, said):
    from block_registry.drawing_qto.drawtakeoff import pdf, titleblock

    path = sheet(_ruled_title(TITLES[0]))
    for module in (pdf, titleblock):
        if hasattr(module, limit[0]):
            monkeypatch.setattr(module, *limit)
    given = {"max_page_bytes": 300} if limit[0] == "MOST_RULE_BYTES" else {}
    block, whole = ask(path, action="title_block", **given), ask(path, **given)
    assert said in block["not_read"] and "a title of several lines can be cut short" in block["not_read"]
    assert any(block["not_read"] in e for e in whole["errors"])
    assert {k: block[k] for k in ("drawing_title", "revision", "scale", "drawing_number")} == {k: whole["drawing"][k] for k in ("drawing_title", "revision", "scale", "drawing_number")}
    if given:
        assert ask(path, action="title_block", max_page_bytes=10_000_000)["drawing_title"] == " ".join(TITLES[0])


# ---------- whose name and which title ----------
@pytest.mark.parametrize("ruled", [True, False])
def test_the_next_heading_is_nobodys_name_and_a_centred_title_is_whole(sheet, ruled):
    """CHECKED was answered with VERIFIED, the heading beside it, and a title of three centred lines with its first."""
    def draw(page):
        heads = [("DRAWN", "GB"), ("CHECKED", "AD/SS"), ("VERIFIED", "KM"), ("APPROVED", "TQ")]
        for i, (head, who) in enumerate(heads):
            put(page, (604 + 60 * i, 530, head, 7))
            centred(page, 630 + 60 * i, 542, who, 7)
        if ruled:
            boxes(page, (600, 460, 840, 520), *((600 + 60 * i, 520, 660 + 60 * i, 548) for i in range(4)), (600, 548, 840, 580))
        put(page, (604, 470, "DRAWING TITLE:", 5), (604, 556, "DRAWING NUMBER:", 5), (640, 570, "QT-ST-77", 9))
        for i, line in enumerate(("STORM CULVERT", "EXPANSION JOINT", "DETAILS")):
            centred(page, 720, 484 + 13 * i, line, 11)

    out = ask(sheet(draw), action="title_block")
    assert [out[k] for k in ("drawn_by", "checked_by", "verified_by", "approved_by")] == ["GB", "AD/SS", "KM", "TQ"]
    assert out["drawing_title"] == "STORM CULVERT EXPANSION JOINT DETAILS" and out["drawing_number"] == "QT-ST-77"


def test_a_sentence_is_no_name_and_a_table_of_revisions_does_not_date_the_sheet(sheet):
    def draw(page):
        boxes(page, *((600 + 80 * j, 400 + 15 * i, 680 + 80 * j, 415 + 15 * i) for i in range(3) for j in range(3)), (600, 445, 840, 480), (600, 480, 720, 520), (720, 480, 840, 520))
        put(page, *((604 + 80 * j, 411 + 15 * i, t, 6) for i, row in enumerate((("P2", "05/06/2025", "KM"), ("P1", "01/02/2025", "KM"), ("REV", "DATE", "AUTHORISED"))) for j, t in enumerate(row)))
        put(page, (604, 455, "THE CONTRACTOR IS NOT RELIEVED OF ANY DUTY BY A REVIEW", 6), (604, 488, "REV", 5), (640, 505, "P2", 10), (724, 488, "DRAWING NO.", 5), (740, 505, "V-12", 9))

    drawing = ask(sheet(draw))["drawing"]
    assert (drawing["approved_by"], drawing["revision"], drawing["drawing_number"]) == (None, "P2", "V-12")


@pytest.mark.parametrize("text", ["REV/ABC", "SCALE!", "DATE(S) OF ISSUE"])
def test_a_label_that_runs_into_a_sign_does_not_stop_the_reading(sheet, text):
    drawing = ask(sheet(lambda page: put(page, (640, 500, text, 7), (640, 520, "DRAWING NO: K-7", 7), (640, 535, "SHEET: 1 OF 2", 7))))["drawing"]
    assert drawing["drawing_number"] == "K-7" and any(text in t for t in (*drawing["notes"], *drawing["title_block_texts"]))


# ---------- letters that are plotted as lines ----------
def _drawn_letters(page, x, y, text, high=8.0):
    """What AutoCAD leaves of a text in a font of its own: strokes, and a mark that holds the words."""
    page.draw_line((x, y), (x + 4, y - high))
    mark = page.add_rect_annot(fitz.Rect(x, y - high, x + 0.6 * high * len(text), y))
    mark.set_info(title="AutoCAD SHX Text", content=text)
    mark.update()


@pytest.mark.parametrize("turned", [0, 90])
def test_letters_plotted_as_lines_are_read_from_the_marks_the_cad_program_left(sheet, turned):
    def draw(page):
        put(page, (60, 100, "ALL CONCRETE TO BE GRADE C40 UNLESS NOTED OTHERWISE", 8), (640, 540, "HS-77", 8))
        for x, y, text in ((640, 530, "DRAWING NO."), (740, 530, "REV"), (740, 540, "C"), (60, 130, "KEEP CLEAR OF THE MAIN"), (60, 130, "KEEP CLEAR OF THE MAIN")):
            _drawn_letters(page, x, y, text)
        page.add_text_annot((400, 300), "Move this").set_info(title="Ana")

    path = sheet(draw, turned=turned)
    out = ask(path)
    drawing = out["drawing"]
    assert (drawing["drawing_number"], drawing["revision"]) == ("HS-77", "C") and drawing["notes"].count("KEEP CLEAR OF THE MAIN") == 1 and drawing["notes_repeated"] == {}
    # and only a person's mark is a reviewer's
    assert [m["content"] for m in out["markups"]] == [m["content"] for m in ask(path, action="markups")["markups"]] == ["Move this"]


def test_what_a_reviewer_drew_and_wrote_is_no_part_of_the_drawing(sheet):
    """A cloud was measured as a closed shape and a comment was among the notes."""
    def draw(page):
        put(page, (60, 100, "ALL CONCRETE TO BE GRADE C40 UNLESS NOTED OTHERWISE", 8))
        page.draw_rect(fitz.Rect(100, 200, 200, 250))
        page.add_rect_annot(fitz.Rect(300, 200, 400, 300)).update()
        page.add_freetext_annot(fitz.Rect(300, 320, 420, 340), "LOWER THIS MANHOLE").update()

    out = ask(sheet(draw))
    assert out["areas_count"] == 1 and out["total_area_pt2"] == 5000 and out["pages"][0]["review_marks_not_measured"] == 2
    assert out["drawing"]["notes"] == ["ALL CONCRETE TO BE GRADE C40 UNLESS NOTED OTHERWISE"] and [m["content"] for m in out["markups"]] == [None, "LOWER THIS MANHOLE"]


# ---------- pictures and scans ----------
def test_a_picture_behind_a_plan_is_named_for_its_words_are_not_read(sheet, monkeypatch):
    monkeypatch.setattr(scan, "available", lambda: False)

    def draw(page):
        photo = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40), 0)
        photo.clear_with(200)
        page.insert_image(fitz.Rect(50, 50, 550, 500), pixmap=photo)
        put(page, *((60, 60 + 12 * i, f"{i + 1}. {n[3:]}", 7) for i, n in enumerate(NOTES[1:])))

    out = ask(sheet(draw))
    assert out["status"] == "success" and len(out["errors"]) == 1 and "A picture covers 45% of this page" in out["errors"][0]


def _as_scan(draw, size, dpi, turned):
    inner = fitz.open().new_page(width=size[0], height=size[1])
    draw(inner)
    picture = inner.get_pixmap(dpi=dpi)

    def show(page):
        page.insert_image(page.rect, pixmap=picture, rotate=turned)
    return show


def _a4(page):
    put(page, (60, 100, "NOTES", 11), (60, 120, "1. ALL CONCRETE TO BE GRADE C40.", 10), (60, 136, "2. BACKFILL IN LAYERS.", 10), (330, 716, "TITLE: SLAB REINFORCEMENT", 10), (330, 732, "DRAWING NO: S-2101", 10),
        (330, 748, "SCALE: 1:50", 10), (330, 764, "DATE: 14/03/2026", 10))


def _a1(page):
    """Letters of 2.5 mm on an A1 sheet, in a ruled title block."""
    put(page, *((1500, 200 + 30 * i, n, 9) for i, n in enumerate(NOTES[1:])))
    boxes(page, (2000, 1400, 2340, 1480), (2000, 1480, 2170, 1540), (2170, 1480, 2340, 1540), (2000, 1540, 2340, 1600))
    put(page, (2008, 1414, "DRAWING TITLE:", 9), (2060, 1438, "SLAB", 16), (2060, 1460, "REINFORCEMENT", 16), (2008, 1494, "SCALE:", 9), (2050, 1520, "1:50", 12), (2178, 1494, "DATE:", 9), (2200, 1520, "14/03/2026", 12),
        (2008, 1554, "DRAWING NUMBER:", 9), (2060, 1585, "S-2101", 16))


@pytest.mark.skipif(not scan.available(), reason="the tesseract program is not installed here")
@pytest.mark.parametrize("draw,size,dpi,turned", [(_a4, (595, 842), 200, 0), (_a4, (595, 842), 200, 90), (_a1, (2384, 1684), 200, 0)])
def test_a_scan_is_read_like_a_typed_sheet(sheet, draw, size, dpi, turned):
    """The first scan was refused, for it writes no room size; on the last the title block was not found."""
    out = ask(sheet(_as_scan(draw, size, dpi, turned), size=size[::-1] if turned else size))
    drawing = out["drawing"]
    assert [drawing[k] for k in ("drawing_number", "drawing_title", "scale", "date")] == ["S-2101", "SLAB REINFORCEMENT", "1:50", "14/03/2026"]
    assert drawing["sources"]["drawing_number"].startswith("ocr") and "tesseract" in drawing["note"]
    wanted = ["1. ALL CONCRETE TO BE GRADE C40.", "2. BACKFILL IN LAYERS."] if draw is _a4 else NOTES[1:]
    said = " ".join(drawing["notes"])
    # a sign or a lone figure may be misread; a note may not be missing
    assert [n for n in wanted if _key(n.split(". ", 1)[1]).strip(".") not in _key(said)] == []


# ---------- sizes of rooms ----------
@pytest.mark.parametrize("text,rooms,left", [
    ("KITCHEN 3,50 X 2,00", [("KITCHEN", 7.0)], None), ("STORE 5.0 X 4.0", [("STORE", 20.0)], None), ("OPENING 0.30 X 0.40", [], ["0.30 X 0.40"]), ("1.20 X 2.40", [], ["1.20 X 2.40"]),
])
def test_a_size_in_metres_is_a_room_or_is_named(sheet, text, rooms, left):
    out = ask(sheet(lambda page: put(page, (60, 100, text, 8), (60, 400, "ALL SIZES ARE IN METRES", 8))))
    assert [(r["name"], r["area_m2"]) for r in out["rooms"]] == rooms and out.get("sizes_that_are_no_room") == left


# ---------- DXF ----------
ezdxf = pytest.importorskip("ezdxf")


@pytest.fixture()
def dxf(tmp_path):
    def make(draw, unit=6):
        doc = ezdxf.new(units=unit)
        draw(doc, doc.modelspace())
        doc.saveas(tmp_path / "plan.dxf")
        return tmp_path / "plan.dxf"
    return make


def _in_attributes(doc, space):
    """A title block as CAD offices make it: a placed block on the paper sheet, its fields in attributes."""
    space.add_text("NOTES:", height=0.25, dxfattribs={"insert": (10, 10)})
    space.add_mtext("1. ALL CONCRETE C40.\\P2. SEE DRAWINGS S-201 AND S-202.", dxfattribs={"insert": (10, 9.5), "char_height": 0.25})
    door = doc.blocks.new("DOOR")
    door.add_attdef("NUM", (0, 0), height=0.2)
    for i in range(2):
        space.add_blockref("DOOR", (i, 20)).add_auto_attribs({"NUM": f"D-{i}01"})
    given = {"DRAWING_NO": "A-101", "TITLE": "PUMP HOUSE", "REV": "B", "SCALE": "1:100 @ A1", "SHEET_NO": "3 OF 12", "OFFICE_REF": "77/3"}
    title = doc.blocks.new("TITLE")
    for i, tag in enumerate(given):
        title.add_attdef(tag, (0, i * 5), height=2)
    doc.layout("Layout1").add_blockref("TITLE", (600, 10)).add_auto_attribs(given)


def _in_texts(doc, space):
    """The same in plain texts of the model space, each label over its value."""
    for y, text in ((40, "NOTES:"), (38, "1. ALL CONCRETE C40."), (36.5, "2. SEE DRAWINGS S-201 AND S-202.")):
        space.add_text(text, height=1, dxfattribs={"insert": (0, y)})
    for x, y, text in ((60, 3, "DRAWING NO: A-101"), (60, 1, "SCALE: 1:100"), (90, 3, "REV: B"), (90, 1, "SHEET NO: 3 OF 12"), (60, 5, "TITLE: PUMP HOUSE"), (20, 20, "D-001"), (25, 20, "D-101")):
        space.add_text(text, height=1, dxfattribs={"insert": (x, y)})


@pytest.mark.parametrize("draw", [_in_attributes, _in_texts])
def test_a_dxf_gives_its_notes_and_its_title_block_too(dxf, draw):
    """Only a count of its texts was given: 'texts_not_measured'."""
    path = dxf(draw)
    out = ask(path)
    drawing = out["drawing"]
    assert [drawing[k] for k in ("drawing_number", "drawing_title", "revision", "scale", "sheet_number")] == ["A-101", "PUMP HOUSE", "B", "1:100", "3 OF 12"]
    notes = " | ".join(drawing["notes"])
    assert "1. ALL CONCRETE C40." in notes and "2. SEE DRAWINGS S-201 AND S-202." in notes and drawing["tags"] == {"D-001": 1, "D-101": 1}
    assert [r["target_drawing"] for r in drawing["cross_refs"]] == ["S-201", "S-202"]
    if draw is _in_attributes:
        assert drawing["other_fields"] == {"OFFICE_REF": "77/3"} and drawing["sources"]["drawing_number"] == "attribute" and drawing["title_block_texts"] == ["1:100 @ A1"]
    assert ask(path, action="title_block")["drawing_number"] == "A-101"


FIELDS_OF_A = {"DRAWING_NO": "A-101", "TITLE": "PUMP HOUSE", "REV": "B"}
WORDS = ["NOTE 1: CONCRETE GRADE C40/50", "ALL REBAR B500B"]


@pytest.mark.parametrize("depth", [0, 1, 2])
@pytest.mark.parametrize("given,words", [(FIELDS_OF_A, WORDS), ({"DOCUMENT_NO": "QX-7", "REV": "3", "SHEET": "2 OF 9"}, ["KEEP CLEAR OF THE MAIN", "LEVELS IN METRES"])])
def test_the_notes_are_kept_however_deep_the_title_block_stands(dxf, depth, given, words):
    """A title block inside another block: its attributes had no owner, nor had the notes, and the notes went with them."""
    def draw(doc, space):
        title = doc.blocks.new("TITLE")
        for i, tag in enumerate(given):
            title.add_attdef(tag, (0, i * 5), height=2)
        door = doc.blocks.new("DOOR")
        door.add_attdef("NUM", (0, 0), height=0.2)
        holder = space
        for n in range(depth):
            inner = doc.blocks.new(f"FRAME{n}")
            holder.add_blockref(f"FRAME{n}", (0, 0))
            holder = inner
        holder.add_blockref("TITLE", (600, 10)).add_auto_attribs(given)
        for i in range(2):
            holder.add_blockref("DOOR", (i * 30, 60)).add_auto_attribs({"NUM": f"D-{i}01"})
        for i, text in enumerate(words):
            space.add_text(text, height=2, dxfattribs={"insert": (100, 100 - 20 * i)})
            holder.add_text(f"{text} AND BELOW", height=2, dxfattribs={"insert": (300, 100 - 20 * i)})

    path = dxf(draw)
    drawing = ask(path)["drawing"]
    assert sorted(drawing["notes"]) == sorted([*words, *(f"{t} AND BELOW" for t in words)]) and drawing["tags"] == {"D-001": 1, "D-101": 1}
    assert drawing["drawing_number"] == next(iter(given.values())) and drawing["revision"] == given["REV"] and drawing["sheet_number"] == given.get("SHEET")
    assert ask(path, action="title_block")["drawing_number"] == drawing["drawing_number"]


def test_two_title_blocks_in_their_frames_do_not_share_their_fields(dxf):
    """Each had no owner, so the second sheet's scale filled the first one's gap."""
    def draw(doc, space):
        for n, given in enumerate(({"DRAWING_NO": "A-101", "REV": "B"}, {"DRAWING_NO": "A-102", "REV": "C", "OFFICE_REF": "77/3"})):
            title, frame = doc.blocks.new(f"TITLE{n}"), doc.blocks.new(f"FRAME{n}")
            for i, tag in enumerate(given):
                title.add_attdef(tag, (0, i * 5), height=2)
            frame.add_blockref(f"TITLE{n}", (10, 10)).add_auto_attribs(given)
            space.add_blockref(f"FRAME{n}", (n * 500, 0))

    from block_registry.drawing_qto.drawtakeoff import dxf as reader

    walk = reader._Walk(ezdxf.readfile(dxf(draw)))
    held = {}
    for entity, _, _ in walk:
        if entity.dxftype() == "ATTRIB":
            held.setdefault(walk.placing, []).append(entity.dxf.text)
    assert sorted(held.values()) == [["A-101", "B"], ["A-102", "C", "77/3"]]


def _with_table(path, rows):
    """A table as AutoCAD writes it, each cell with the codes of its letters. ezdxf reads such tables and does not write them."""
    tags = [(0, "ACAD_TABLE"), (5, "FFF1"), (100, "AcDbEntity"), (8, "0"), (100, "AcDbBlockReference"), (2, "*T1"), (10, 0.0), (20, 0.0), (30, 0.0), (100, "AcDbTable"),
            (91, len(rows)), (92, len(rows[0]))]
    for cell in (c for row in rows for c in row):
        tags += [(171, 1), (301, "CELL_VALUE"), (302, cell)]
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index("ENTITIES")
    end = next(i for i in range(start, len(lines)) if lines[i] == "ENDSEC") - 1
    path.write_text("\n".join([*lines[:end], *(str(v) for tag in tags for v in tag), *lines[end:], ""]), encoding="utf-8")
    return path


@pytest.mark.parametrize("cells,said", [
    ([[r"{\fCalibri|b1|i0|c0;BAR MARK}", r"{\fCalibri|b1|i0|c0;SIZE}"], [r"\A1;{\H0.7x;\C1;B-01}", r"%%c16"]], [["BAR MARK", "SIZE"], ["B-01", "\u00d816"]]),
    ([[r"\pxqc;{\W0.8;DOOR\PTYPE}", "WIDTH"], ["D1", r"900\~mm"], ["D2", r"{\LFIRE} RATED"]], [["DOOR TYPE", "WIDTH"], ["D1", "900 mm"], ["D2", "FIRE RATED"]]),
])
def test_the_cells_of_a_dxf_table_are_words_without_the_codes_of_their_letters(dxf, cells, said):
    path = _with_table(dxf(lambda doc, space: space.add_line((0, 0), (5, 0))), cells)
    for table in (ask(path)["tables"][0], ask(path, action="tables")["tables"][0]):
        assert [table["header"], *table["rows"]] == said


def test_a_note_with_a_blank_that_does_not_break_has_a_blank(dxf):
    path = dxf(lambda doc, space: space.add_mtext(r"COVER 40\~mm\PLAPS 50\~DIAMETERS", dxfattribs={"insert": (0, 0), "char_height": 1}))
    notes = " | ".join(ask(path)["drawing"]["notes"])
    assert "COVER 40 mm" in notes and "LAPS 50 DIAMETERS" in notes


def test_the_words_of_a_dxf_are_given_also_when_its_sizes_cannot_be_told(dxf):
    def draw(doc, space):
        _in_texts(doc, space)
        space.add_line((0, 0), (5, 0))

    out = ask(dxf(draw, unit=0))
    assert out["status"] == "error" and out["needs"] == "drawing_unit" and out["drawing"]["drawing_number"] == "A-101"


SQUARE = [(0, 0), (5, 0), (5, 4), (0, 4)]


@pytest.mark.parametrize("hole,area", [([(1, 1), (2, 1), (2, 2), (1, 2)], 19.0), ([(1, 1), (4, 1), (4, 3), (1, 3)], 14.0)])
def test_an_outline_and_its_own_hatch_are_one_volume(dxf, hole, area):
    """5 x 4 with an opening, 0.2 thick: 7.8 m3 were answered where 3.8 stand."""
    def draw(doc, space):
        space.add_lwpolyline(SQUARE, close=True)
        hatch = space.add_hatch()
        hatch.paths.add_polyline_path(SQUARE)
        hatch.paths.add_polyline_path(hole, flags=0)

    out = ask(dxf(draw), height_m=0.2)
    assert out["total_volume_m3"] == pytest.approx(area * 0.2) and out["total_area_m2"] == out["outermost_area_m2"] == area
    assert out["areas"][0]["net_area_in"] == 1


def test_a_shape_in_a_shape_is_no_second_volume_and_the_answer_says_so(dxf):
    def draw(doc, space):
        space.add_lwpolyline(SQUARE, close=True)
        space.add_lwpolyline([(1, 1), (2, 1), (2, 2), (1, 2)], close=True)
        space.add_lwpolyline([(10, 0), (12, 0), (12, 1), (10, 1)], close=True)

    out = ask(dxf(draw), height_m=0.5)
    assert out["total_volume_m3"] == pytest.approx((20 + 2) * 0.5) and [v["in_total"] for v in out["volumes"]] == [True, True, False]
    assert "neither taken off nor added" in " ".join(out["notes"])
