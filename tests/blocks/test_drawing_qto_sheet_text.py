"""drawing_qto reads what a sheet says: title block, notes, tables, markups. Every sheet is made here; all names are invented."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.blocks.drawing_qto import DrawingQTOBlock

fitz = pytest.importorskip("fitz")

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"
W, H = 842.0, 595.0


def ask(path, **settings):
    out = asyncio.run(DrawingQTOBlock().process(None, {**settings, "file_path": str(path)}))
    json.dumps(out)
    return out


@pytest.fixture()
def sheet(tmp_path):
    def make(*draws, name="sheet.pdf", turned=0):
        doc = fitz.open()
        for draw in draws:
            page = doc.new_page(width=W, height=H)
            draw(page)
            page.set_rotation(turned)
        doc.save(tmp_path / name)
        doc.close()
        return tmp_path / name
    return make


def put(page, *texts):
    for x, y, text, size in texts:
        page.insert_text((x, y), text, fontsize=size)


NOTE = "ALL CONCRETE TO BE GRADE C40 UNLESS NOTED OTHERWISE"


def foot_block(page):
    """Labels over their values in boxes along the foot of the sheet."""
    put(page, (60, 120, NOTE, 8), (300, 300, "2400", 3))
    cells = [(20, 512, "PROJECT", "FENWICK REACH DRAINAGE UPGRADE", 7), (225, 512, "CONSULTANT", "MORROW VARGA PARTNERS", 12),
             (430, 512, "TITLE", "CULVERT HEADWALL DETAILS", 9), (635, 512, "DRAWING NO", "MVP-FR-ST-0042", 9), (20, 552, "DRAWN", "K. OSTLUND", 7),
             (120, 552, "CHECKED", None, 7), (225, 552, "APPROVED", "T. QUILLON", 7), (330, 552, "SCALE", "1:250", 7), (430, 552, "REV", "C", 7),
             (530, 552, "DATE", "14/03/2026", 7), (635, 552, "SHEET", "3 OF 7", 7)]
    for x, y, label, value, size in cells:
        put(page, (x + 3, y + 7, label, 5))
        if value:
            put(page, (x + 3, y + 10 + size, value, size))


FOOT = {"drawing_number": "MVP-FR-ST-0042", "drawing_title": "CULVERT HEADWALL DETAILS", "revision": "C", "scale": "1:250", "date": "14/03/2026",
        "drawn_by": "K. OSTLUND", "checked_by": None, "approved_by": "T. QUILLON", "project_name": "FENWICK REACH DRAINAGE UPGRADE",
        "consultant": "MORROW VARGA PARTNERS", "sheet_number": "3 OF 7"}


def side_block(page):
    """A column down the right side, values under or after their labels, a title on two lines."""
    put(page, (60, 120, NOTE, 8), (690, 50, "HOLLOWAY STROM ENGINEERS", 9), (690, 90, "PROJECT", 5), (690, 102, "ASHCOMBE RIDGE LINK", 7),
        (690, 140, "DRAWING TITLE", 5), (690, 152, "PUMP STATION", 8), (690, 163, "GENERAL ARRANGEMENT", 8), (690, 200, "DRAWN BY", 5),
        (690, 212, "L. BRANNIGAN", 7), (690, 300, "SCALE: 1:50", 7), (690, 340, "REV: B2", 7), (690, 380, "DATE", 5), (690, 392, "2025-11-02", 7),
        (690, 430, "DRAWING NO.", 5), (690, 442, "HS-AR-0907", 8), (690, 475, "SHEET 1 OF 1", 6))


SIDE = {"drawing_number": "HS-AR-0907", "drawing_title": "PUMP STATION GENERAL ARRANGEMENT", "revision": "B2", "scale": "1:50",
        "date": "2025-11-02", "drawn_by": "L. BRANNIGAN", "project_name": "ASHCOMBE RIDGE LINK", "sheet_number": "1 OF 1", "client": None}


@pytest.mark.parametrize("draw,wanted", [(foot_block, FOOT), (side_block, SIDE)])
@pytest.mark.parametrize("turned", [0, 90, 180, 270])
def test_a_title_block_is_read_by_its_labels_however_the_sheet_is_turned(sheet, draw, wanted, turned):
    path = sheet(draw, turned=turned)
    out = ask(path, action="title_block")
    assert {k: out[k] for k in wanted} == wanted
    assert all(out["sources"][k] == "label" for k, v in wanted.items() if v)
    drawing = ask(path)["drawing"]
    assert NOTE in drawing["notes"]
    assert not any(v in note for v in wanted.values() if v and len(v) > 2 for note in drawing["notes"]), drawing["notes"]
    if draw is foot_block:
        assert drawing["dimensions"] == ["2400"]


def test_a_sheet_whose_text_runs_up_the_page_is_read_too(sheet):
    def draw(page):
        for y, text in ((500, "DRAWING NO: K-77"), (400, "SCALE: 1:20"), (300, "REV: 3")):
            page.insert_text((W - 30, y), text, fontsize=8, rotate=90)

    out = ask(sheet(draw), action="title_block")
    assert (out["drawing_number"], out["scale"], out["revision"]) == ("K-77", "1:20", "3")


@pytest.mark.parametrize("texts,wanted", [
    # nothing is taken from the next label, on one line or on two
    ([(600, 560, "DRAWN BY:   CHECKED BY: J SMITH", 7), (600, 575, "SCALE: 1:5", 7)], {"drawn_by": None, "checked_by": "J SMITH", "scale": "1:5"}),
    ([(600, 540, "DRAWN BY J SMITH DATE 01/02/2026", 7), (600, 560, "REV: A", 7)], {"drawn_by": "J SMITH", "date": "01/02/2026", "revision": "A"}),
    # a label word inside a value, and inside a sentence
    ([(500, 540, "PROJECT: ENGINEER HOUSE", 7), (500, 560, "TITLE: DATE PALM LAYOUT", 7)], {"project_name": "ENGINEER HOUSE", "drawing_title": "DATE PALM LAYOUT", "date": None}),
    ([(500, 540, "SUBTITLE BLOCK AND PROJECT REQUIREMENTS APPLY", 7), (500, 560, "REV: D", 7)], {"project_name": None, "revision": "D"}),
])
def test_a_value_stops_at_the_next_label_and_a_sentence_is_no_field(sheet, texts, wanted):
    out = ask(sheet(lambda page: put(page, *texts)), action="title_block")
    assert {k: out[k] for k in wanted} == wanted


def test_a_number_without_a_label_is_kept_as_written_and_several_are_left_to_the_reader(sheet):
    one = ask(sheet(lambda page: put(page, (640, 560, "AB-CD-101-GF", 8), (640, 540, "KEY PLAN", 10)), name="other_name.pdf"), action="title_block")
    assert one["drawing_number"] == "AB-CD-101-GF" and one["sources"]["drawing_number"] == "the only code in the title block"
    # the largest words are mostly the client's or the project's name: they are shown as what could be the title, not as the title
    assert one["drawing_title"] is None and one["title_candidates"] == ["KEY PLAN"]
    two = sheet(lambda page: put(page, (640, 560, "AB-CD-101-GF", 8), (640, 540, "JOB-7781", 10)))
    out = ask(two, action="title_block")
    assert out["drawing_number"] is None and out["drawing_number_candidates"] == ["JOB-7781", "AB-CD-101-GF"]
    assert ask(two, action="title_block", number_pattern=r"AB-[A-Z]{2}-\d{3}-[A-Z]{2}")["drawing_number"] == "AB-CD-101-GF"


def test_a_discipline_is_named_only_by_its_label_or_by_the_projects_own_codes(sheet):
    path = sheet(foot_block)
    assert ask(path, action="title_block")["discipline"] is None
    out = ask(path, action="title_block", discipline_codes={"ST": "Structures"})
    assert out["discipline"] == "Structures" and out["sources"]["discipline"] == "discipline_codes"
    labelled = sheet(lambda page: put(page, (600, 540, "DISCIPLINE: DRAINAGE", 7), (600, 560, "REV: A", 7)))
    assert ask(labelled, action="title_block", discipline_codes={"ST": "Structures"})["discipline"] == "DRAINAGE"


def test_every_sheet_of_a_set_keeps_its_own_title_block(sheet):
    def one(title, number):
        return lambda page: put(page, (20, 525, "MORROW VARGA PARTNERS", 14), (330, 535, title, 9), (640, 527, "DRAWING NO", 5), (640, 537, number, 8),
                                (640, 560, "14/03/2026", 7))

    out = ask(sheet(one("RETAINING WALL ELEVATIONS", "MV-101"), one("RETAINING WALL SECTIONS", "MV-102")))
    # what stands on every sheet is no sheet's title, so it comes last among what could be
    assert [(s["drawing_number"], s["drawing_title"], s["title_candidates"]) for s in out["sheets"]] == [
        ("MV-101", None, ["RETAINING WALL ELEVATIONS", "MORROW VARGA PARTNERS"]), ("MV-102", None, ["RETAINING WALL SECTIONS", "MORROW VARGA PARTNERS"])]


def test_notes_that_differ_by_one_figure_are_both_kept(sheet):
    lines = ["SLAB THICKNESS 200 MM ZONE A", "SLAB THICKNESS 250 MM ZONE B", "SLAB THICKNESS 250 MM ZONE B"]
    drawing = ask(sheet(lambda page: put(page, *((60, 80 + 20 * i, t, 8) for i, t in enumerate(lines)))))["drawing"]
    assert drawing["notes"] == lines[:2] and drawing["notes_repeated_count"] == 1


def test_references_tags_and_dimensions_are_told_apart(sheet):
    texts = ["MATCH LINE : FOR REFERENCE REFER TO SHEET NO : 03", "SEE DRAWING S-201 FOR REINFORCEMENT", "CONTINUED ON 12", "D-101", "D-101",
             "6000", "2.40 x 1.20", "0+125.500", "BLOCKWORK 200 THICK"]
    drawing = ask(sheet(lambda page: put(page, *((60, 60 + 25 * i, t, 8) for i, t in enumerate(texts)))))["drawing"]
    assert {(r["ref_type"], r["target_drawing"]) for r in drawing["cross_refs"]} == {("match_line", "03"), ("reference", "S-201"), ("continuation", "12")}
    assert drawing["tags"] == {"D-101": 2} and drawing["dimensions"] == ["6000", "2.40 x 1.20"] and drawing["positions"] == ["0+125.500"]
    assert drawing["notes"][-1] == "BLOCKWORK 200 THICK"


@pytest.mark.parametrize("name,number,title,sheet_number", [
    ("synthetic_tm_detail.pdf", "PK-INF-001-0000-FRM-DWG-TM-200-1100010-A", "TRAFFIC MANAGEMENT DETAIL", "11 OF 20"),
    ("synthetic_tm_keyplan.pdf", "PK-INF-001-0000-FRM-DWG-TM-200-0015001", "TRAFFIC MANAGEMENT KEY PLAN", "1 OF 20"),
])
def test_two_full_sheets_with_a_hundred_tags_each(name, number, title, sheet_number):
    drawing = ask(FIXTURES / name)["drawing"]
    assert (drawing["drawing_number"], drawing["title_candidates"][0], drawing["sheet_number"]) == (number, title, sheet_number)
    assert drawing["scale"] == "1:500" and drawing["discipline"] is None and drawing["project_name"] == "SAMPLE ROAD UPGRADE"
    assert drawing["cad_tags_filtered_count"] >= 90 and {r["target_drawing"] for r in drawing["cross_refs"]} == {"10", "12"}


# ---------- tables and markups ----------
def grid(page, rows, x=40, y=40, wide=110, high=40):
    for i in range(len(rows) + 1):
        page.draw_line((x, y + i * high), (x + wide * len(rows[0]), y + i * high))
    for i in range(len(rows[0]) + 1):
        page.draw_line((x + i * wide, y), (x + i * wide, y + high * len(rows)))
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            page.insert_text((x + j * wide + 5, y + i * high + 25), cell, fontsize=9)


BARS = [["BAR MARK", "DIAMETER", "QTY"], ["B1", "16", "48"], ["B2", "20", "24"]]
VALVES = [["VALVE", "BORE"], ["V-1", "150"], ["V-2", ""]]


def test_ruled_tables_come_back_cell_by_cell_and_their_kind_is_a_hint(sheet):
    out = ask(sheet(lambda page: grid(page, BARS), lambda page: grid(page, VALVES)), action="tables")
    assert [(t["page"], t["header"], t["rows"], t["kind_hint"]) for t in out["tables"]] == [
        (1, BARS[0], BARS[1:], "rebar_schedule"), (2, VALVES[0], VALVES[1:], None)]
    assert ask(sheet(lambda page: grid(page, BARS), lambda page: grid(page, VALVES)), action="tables", page=2)["tables_count"] == 1
    none = ask(sheet(lambda page: put(page, (50, 50, NOTE, 8))), action="tables")
    assert none["tables"] == [] and "No ruled table" in none["note"]


@pytest.mark.parametrize("turned,box", [(0, [40, 40, 370, 160]), (90, [435, 40, 555, 370]), (180, [472, 435, 802, 555]), (270, [40, 472, 160, 802])])
def test_a_table_on_a_turned_sheet_keeps_its_rows_and_stands_where_it_is_seen(sheet, turned, box):
    table = ask(sheet(lambda page: grid(page, BARS), turned=turned), action="tables")["tables"][0]
    assert table["header"] == BARS[0] and table["rows"] == BARS[1:] and table["bbox"] == pytest.approx(box, abs=0.1)


def test_markups_come_back_with_their_author(sheet):
    def draw(page):
        put(page, (50, 50, NOTE, 8))
        for text, who, x in (("Check cover", "Ana", 100), ("Revise slab", "Bo", 300)):
            mark = page.add_text_annot((x, 100), text)
            mark.set_info(title=who)
            mark.update()

    out = ask(sheet(draw), action="markups")
    assert [(m["content"], m["author"], m["page"], m["type"]) for m in out["markups"]] == [("Check cover", "Ana", 1, "Text"), ("Revise slab", "Bo", 1, "Text")]
    assert ask(sheet(foot_block), action="markups")["note"] == "The pages hold no markup."


# ---------- refusals and scans ----------
def test_a_page_without_a_title_block_and_an_empty_page_are_refused(sheet):
    assert "No title block" in ask(sheet(lambda page: put(page, (60, 100, NOTE, 8))), action="title_block")["error"]
    assert "empty" in ask(sheet(lambda page: None), action="title_block")["error"]
    for settings, said in (({"discipline_codes": {}}, "must name each code"), ({"number_pattern": "(["}, "regular expression"), ({"number_pattern": 7}, "regular expression"),
                           ({"ocr": "yes"}, "true or false"), ({"ocr_language": "e;ng"}, "language code"), ({"page": 2}, "there is no page 2")):
        assert said in ask(sheet(foot_block), action="title_block", **settings)["error"]


def _picture(page):
    doc = fitz.open()
    doc.new_page(width=400, height=300).draw_rect(fitz.Rect(10, 10, 100, 100))
    page.insert_image(page.rect, stream=doc[0].get_pixmap().tobytes("png"))


def _read_as(monkeypatch, *lines):
    """tesseract answers with these lines, one under the other, each word with how sure it is."""
    from block_registry.drawing_qto.drawtakeoff import scan

    words = []
    for n, text in enumerate(lines):
        x = 500.0
        for word in text.split():
            sure = 30.0 if word.startswith("?") else 95.0
            words.append({"text": word.lstrip("?"), "box": (x, 510 + 15 * n, x + 6 * len(word), 519 + 15 * n), "size": 8.0, "sure": sure})
            x += 6 * len(word) + 4
    monkeypatch.setattr(scan, "available", lambda: True)
    monkeypatch.setattr(scan, "words_of", lambda page, language: (words, 0, []))


@pytest.mark.parametrize("read,number,room", [(("DRAWING NO: S-201", "REV: B", "BEDROOM 1 4.00 X 3.60"), "S-201", 14.4), ((), None, None)])
def test_a_scan_gives_what_tesseract_reads_and_nothing_read_is_no_success(sheet, monkeypatch, read, number, room):
    _read_as(monkeypatch, *read)
    path = sheet(_picture)
    block, rooms = ask(path, action="title_block"), ask(path, action="measure")
    if number is None:
        assert block["status"] == rooms["status"] == "error" and "no text could be read" in block["error"]
    else:
        assert block["drawing_number"] == number and block["sources"]["drawing_number"] == "ocr" and "tesseract" in block["note"]
        assert rooms["rooms"][0]["area_m2"] == room and rooms["rooms"][0]["source"] == "ocr"


@pytest.mark.parametrize("lines", [("NOTES", "1. ALL CONCRETE TO BE GRADE C40.", "DRAWING NO: S-2101", "REV: C"), ("PIPE BEDDING CLASS B", "SEE SHEETS 4 AND 5", "SCALE: 1:20", "TITLE: OUTFALL")])
def test_a_scan_without_a_room_size_is_read_and_a_word_not_sure_of_is_named(sheet, monkeypatch, lines):
    """`read` refused every scan that had no room size on it: "nothing to measure"."""
    _read_as(monkeypatch, *lines, "?smudge")
    out = ask(sheet(_picture))
    assert out["status"] == "success" and out["drawing"]["notes"][:1] == [lines[0]] and out["drawing"]["unsure_texts"] == ["smudge"]
    assert (out["drawing"]["drawing_number"], out["drawing"]["scale"]) == (("S-2101", None) if "NOTES" in lines else (None, "1:20"))


# ---------- the block outside the Store ----------
def test_the_folder_alone_works_in_an_empty_place_and_again_after_a_restart(tmp_path):
    """The block as a product gets it: its folder and nothing of the Store, in a fresh program, twice."""
    here = tmp_path / "vendor" / "drawing_qto"
    shutil.copytree(ROOT / "block_registry" / "drawing_qto", here, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "use.py").write_text(
        "import importlib.util, json, math, sys, ezdxf, fitz\n"
        "spec = importlib.util.spec_from_file_location('drawing_block', sys.argv[1])\n"
        "block = importlib.util.module_from_spec(spec); spec.loader.exec_module(block)\n"
        "doc = ezdxf.new(); doc.units = 6; doc.modelspace().add_lwpolyline([(0, 0, 1), (2, 0, 1)], format='xyb', close=True); doc.saveas('a.dxf')\n"
        "pdf = fitz.open(); page = pdf.new_page(); page.insert_text((300, 800), 'DRAWING NO: Z-9'); page.draw_rect((10, 10, 60, 30)); pdf.save('a.pdf')\n"
        "print(json.dumps({'area': block.take_off('a.dxf')['total_area_m2'], 'run': block.run(file_path='a.pdf', action='title_block')['drawing_number'],\n"
        "  'points': block.run(file_path='a.pdf', action='measure')['areas'][0]['area_pt2'], 'nothing': block.run()['error'],\n"
        "  'store': sorted(m for m in sys.modules if m.split('.')[0] in ('app', 'block_registry'))}))\n", encoding="utf-8")
    for _ in range(2):
        done = subprocess.run([sys.executable, "use.py", str(here / "block.py")], cwd=tmp_path, capture_output=True, text=True, env=_clean_env(), check=False)
        assert done.returncode == 0, done.stderr
        out = json.loads(done.stdout)
        assert out == {"area": pytest.approx(3.142), "run": "Z-9", "points": 1000, "nothing": out["nothing"], "store": []}
        assert "No file_path" in out["nothing"]


def _clean_env():
    import os

    return {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}


def test_the_card_names_the_folder_its_actions_and_no_other_block():
    card = json.loads((ROOT / "block_registry" / "drawing_qto" / "block.json").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("drawing_card_block", ROOT / "block_registry" / "drawing_qto" / "block.py")
    block = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(block)
    assert card["package"] == "drawtakeoff" and card["requires"] == [] and card["permissions"]["blocks"] == []
    action = next(i for i in card["inputs"] if i["name"] == "action")
    assert action["options"] == list(block.ACTIONS)
    assert {i["name"] for i in card["inputs"]} - {"input", "action"} == {s for names in block.ACTIONS.values() for s in names}
    for source in (ROOT / "block_registry" / "drawing_qto" / "drawtakeoff").glob("*.py"):
        assert "app." not in source.read_text(encoding="utf-8").replace("app.blocks", "app."), source.name
