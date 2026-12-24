"""The construction container reads a drawing through the drawing_qto block: its tables, its markups, its title block."""

from __future__ import annotations

import asyncio

import pytest

from app.containers.construction import ConstructionContainer

fitz = pytest.importorskip("fitz")


def _grid(page, rows):
    for i in range(len(rows) + 1):
        page.draw_line((40, 40 + 40 * i), (40 + 110 * len(rows[0]), 40 + 40 * i))
    for i in range(len(rows[0]) + 1):
        page.draw_line((40 + 110 * i, 40), (40 + 110 * i, 40 + 40 * len(rows)))
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            page.insert_text((45 + 110 * j, 65 + 40 * i), cell, fontsize=9)


@pytest.fixture()
def ingest(tmp_path):
    def run(draw):
        doc = fitz.open()
        draw(doc.new_page(width=842, height=595))
        doc.save(tmp_path / "sheet.pdf")
        doc.close()
        return asyncio.run(ConstructionContainer()._process_drawing(str(tmp_path / "sheet.pdf"), {}))
    return run


def test_a_bar_schedule_a_comment_and_a_boxed_title_block_survive_the_ingest(ingest):
    rows = [["BAR MARK", "DIAMETER", "QTY"], ["B1", "16", "48"], ["B2", "20", "24"]]

    def draw(page):
        _grid(page, rows)
        page.add_text_annot((500, 100), "Confirm the cover").set_info(title="Ana")
        # the value stands under its label, which the text of the page alone does not tell
        for x, label, value in ((560, "DRAWING NO", "S-201"), (660, "SCALE", "1:50"), (740, "REV", "B")):
            page.insert_text((x, 540), label, fontsize=5)
            page.insert_text((x, 550), value, fontsize=8)

    out = ingest(draw)
    assert out["tables"][0]["header"] == rows[0] and out["tables"][0]["rows"] == rows[1:] and out["tables"][0]["kind_hint"] == "rebar_schedule"
    assert [(a["content"], a["author"]) for a in out["annotations"]] == [("Confirm the cover", "Ana")]
    assert [out["title_block"][k] for k in ("drawing_number", "scale", "revision", "drawn_by")] == ["S-201", "1:50", "B", None]
    assert out["scale"] == "1:50"


def test_a_plain_page_has_none_of_them(ingest):
    out = ingest(lambda page: page.insert_text((50, 100), "BACKFILL IN LAYERS"))
    assert out["tables"] == [] and out["annotations"] == [] and out["title_block"]["fields_found"] == 0


@pytest.mark.parametrize("text,wanted,found", [
    ("PROJECT: NORTH DEPOT\nCLIENT: EXAMPLE PROPERTIES\nDRAWING TITLE: SLAB REINFORCEMENT\nDRAWING NO: S-2101-004\nREV: C2\nSCALE: 1:50\n"
     "DATE: 14/03/2026\nDRAWN BY: A. Haddad\nSHEET: 4 OF 12",
     {"project_name": "NORTH DEPOT", "client": "EXAMPLE PROPERTIES", "drawing_title": "SLAB REINFORCEMENT", "drawing_number": "S-2101-004",
      "revision": "C2", "scale": "1:50", "date": "14/03/2026", "drawn_by": "A. Haddad", "sheet_number": "4 OF 12", "discipline": None}, 9),
    ("DRAWN BY:\nCHECKED BY: M. Rahman\nDATE:\n", {"drawn_by": None, "checked_by": "M. Rahman", "date": None}, 1),
    ("SUBTITLE BLOCK AND PROJECT REQUIREMENTS APPLY", {"drawing_title": None, "project_name": None}, 0),
    ("", {"drawing_number": None}, 0),
])
def test_labelled_fields_of_plain_text(text, wanted, found):
    out = ConstructionContainer()._extract_title_block({"raw_text": text})
    assert {k: out[k] for k in wanted} == wanted and out["fields_found"] == found


def test_a_page_that_cannot_be_read_is_reported_and_not_taken_for_empty(caplog):
    class Broken:
        number, rotation, rotation_matrix = 3, 0, None

        def get_text(self, _):
            raise RuntimeError("damaged")

        def annots(self):
            raise RuntimeError("damaged")

    box = ConstructionContainer()
    with caplog.at_level("WARNING"):
        assert box._extract_tables_advanced(Broken()) == [] and box._extract_annotations(Broken()) == []
    said = [r.getMessage() for r in caplog.records]
    assert sum("could not read page 3" in s for s in said) == 2
