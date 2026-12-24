"""drawing_qto measures DXF and PDF drawings made here, against figures worked out by hand (each beside its drawing)."""

from __future__ import annotations

import asyncio
import json
import math

import pytest

from tests.blocks.as_the_program import by_the_program
from app.blocks.drawing_qto import DrawingQTOBlock

ezdxf = pytest.importorskip("ezdxf")
fitz = pytest.importorskip("fitz")

MM, M, FT = 4, 6, 2


def ask(path, **settings):
    out = asyncio.run(DrawingQTOBlock().process(None, {**settings, "file_path": str(path)}))
    json.dumps(out)  # plain numbers only: a product stores and sends the answer
    return out


@pytest.fixture()
def dxf(tmp_path):
    def make(draw, units=M, name="plan.dxf"):
        doc = ezdxf.new()
        doc.units = units
        draw(doc, doc.modelspace())
        doc.saveas(tmp_path / name)
        return tmp_path / name
    return make


@pytest.fixture()
def pdf(tmp_path):
    def make(*draws, name="sheet.pdf", size=(842, 595), turned=0):
        doc = fitz.open()
        for draw in draws:
            page = doc.new_page(width=size[0], height=size[1])
            draw(page)
            page.set_rotation(turned)
        doc.save(tmp_path / name)
        doc.close()
        return tmp_path / name
    return make


def shut(page, points):
    shape = page.new_shape()
    shape.draw_polyline(points)
    shape.finish(closePath=True)
    shape.commit()


# ---------- DXF: lengths and areas ----------
@pytest.mark.parametrize("units,size,length,area", [
    (MM, 1000, 20.0 + 5.0, 24.0),           # a room of 6 by 4 m drawn in millimetres, and a line of 5 m
    (FT, 1, 25 * 0.3048, 24 * 0.3048 ** 2),  # the same figures in feet
])
def test_a_room_and_a_line_in_the_drawings_own_unit(dxf, units, size, length, area):
    def draw(doc, m):
        m.add_lwpolyline([(0, 0), (6 * size, 0), (6 * size, 4 * size), (0, 4 * size)], close=True, dxfattribs={"layer": "ROOMS"})
        m.add_line((0, 10 * size), (3 * size, 14 * size), dxfattribs={"layer": "PIPE"})

    out = ask(dxf(draw, units))
    assert out["status"] == "success"
    assert out["total_length_m"] == pytest.approx(length, abs=1e-3)
    assert out["total_area_m2"] == pytest.approx(area, abs=1e-3)
    rows = {r["layer"]: r for r in out["by_layer"]}
    assert rows["PIPE"]["length_m"] == pytest.approx(length / 5, abs=1e-3) and rows["PIPE"]["area_m2"] == 0
    assert rows["ROOMS"]["area_m2"] == pytest.approx(area, abs=1e-3)


@pytest.mark.parametrize("points,area,perimeter", [
    ([(0, 0, 1), (2, 0, 1)], math.pi, 2 * math.pi),                                        # a full circle of radius 1
    ([(0, 0, 0), (4, 0, 1), (4, 2, 0), (0, 2, 0)], 8 + math.pi / 2, 10 + math.pi),         # a 4 by 2 slab with a round end
    ([(0, 0, 0), (4, 0, -1), (4, 2, 0), (0, 2, 0)], 8 - math.pi / 2, 10 + math.pi),        # the same end cut inward
    ([(0, 0, math.tan(math.pi / 8)), (3, 3, 0), (0, 3, 0)], 9 * math.pi / 4, 6 + 1.5 * math.pi),  # a quarter circle, radius 3
])
@pytest.mark.parametrize("old_style", [False, True])
def test_a_closed_outline_with_arcs_has_the_area_of_its_arcs(dxf, points, area, perimeter, old_style):
    def draw(doc, m):
        (m.add_polyline2d if old_style else m.add_lwpolyline)(points, format="xyb", close=True)

    out = ask(dxf(draw))
    assert out["total_area_m2"] == pytest.approx(area, abs=1e-3)
    assert out["areas"][0]["perimeter_m"] == pytest.approx(perimeter, abs=1e-3)
    assert out["total_length_m"] == pytest.approx(perimeter, abs=1e-3)


def test_a_circle_an_ellipse_and_a_closed_curve(dxf):
    def draw(doc, m):
        m.add_circle((0, 0), 1)
        m.add_ellipse((10, 0), major_axis=(3, 0), ratio=0.5)
        m.add_ellipse((20, 0), major_axis=(2, 0), ratio=1.0, start_param=0, end_param=math.pi)
        # four quarter circles of radius 2 as one closed curve of the third degree
        k = 2 * 4 / 3 * (math.sqrt(2) - 1)
        m.add_open_spline([(32, 0), (32, k), (30 + k, 2), (30, 2), (30 - k, 2), (28, k), (28, 0), (28, -k), (30 - k, -2), (30, -2),
                           (30 + k, -2), (32, -k), (32, 0)], degree=3,
                          knots=[0, 0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4, 4])

    out = ask(dxf(draw))
    areas = {a["type"]: a["area_m2"] for a in out["areas"]}
    assert areas["circle"] == pytest.approx(math.pi, abs=1e-3)
    assert areas["ellipse"] == pytest.approx(math.pi * 3 * 1.5, abs=1e-3)
    assert areas["spline"] == pytest.approx(4 * math.pi, rel=1e-3)
    lengths = sorted(m["length_m"] for m in out["measurements"] if m["type"] == "ellipse")
    assert lengths[0] == pytest.approx(2 * math.pi, abs=1e-3)      # the half ellipse is a half circle of radius 2
    assert lengths[1] == pytest.approx(14.5325, abs=1e-3)          # 4 a E(e) with a = 3, b = 1.5


def test_the_area_of_a_site_far_from_the_origin_is_not_drowned(dxf):
    x, y = 512_345.25, 2_712_345.75
    out = ask(dxf(lambda d, m: m.add_lwpolyline([(x, y, 0), (x + 4, y, 1), (x + 4, y + 2, 0), (x, y + 2, 0)], format="xyb", close=True)))
    assert out["total_area_m2"] == pytest.approx(8 + math.pi / 2, abs=1e-3)


# ---------- DXF: hatches ----------
def _square(path, x, y, side, flags):
    path.add_polyline_path([(x, y), (x + side, y), (x + side, y + side), (x, y + side)], flags=flags)


@pytest.mark.parametrize("flags", [(1, 0), (1, 4), (1, 16), (0, 0)])
def test_a_hatch_with_a_hole_loses_the_hole_whatever_its_flags_say(dxf, flags):
    def draw(doc, m):
        h = m.add_hatch()
        _square(h.paths, 0, 0, 4, flags[0])
        _square(h.paths, 1, 1, 1, flags[1])

    out = ask(dxf(draw))
    assert out["total_area_m2"] == pytest.approx(16 - 1, abs=1e-3)
    assert out["areas"][0]["holes"] == 1


def test_an_island_in_a_hole_is_filled_again_only_when_the_hatch_says_so(dxf):
    def draw(style):
        def inner(doc, m):
            h = m.add_hatch()
            h.dxf.hatch_style = style
            for x, side in ((0, 10), (2, 6), (4, 2)):
                _square(h.paths, x, x, side, 0)
        return inner

    assert ask(dxf(draw(0)))["total_area_m2"] == pytest.approx(100 - 36 + 4, abs=1e-3)
    assert ask(dxf(draw(1)))["total_area_m2"] == pytest.approx(100 - 36, abs=1e-3)


def test_a_hatch_bounded_by_edges_is_measured_in_whatever_order_they_come(dxf):
    def draw(doc, m):
        e = m.add_hatch(dxfattribs={"layer": "SLAB"}).paths.add_edge_path()
        e.add_line((0, 0), (4, 0))
        e.add_line((0, 0), (0, 2))
        e.add_arc((4, 1), 1, -90, 90)
        e.add_line((0, 2), (4, 2))
        e = m.add_hatch(dxfattribs={"layer": "POND"}).paths.add_edge_path()
        e.add_ellipse((20, 0), (3, 0), 0.5, 0, 360)

    rows = {r["layer"]: r["area_m2"] for r in ask(dxf(draw))["by_layer"]}
    assert rows == {"SLAB": pytest.approx(8 + math.pi / 2, abs=1e-3), "POND": pytest.approx(4.5 * math.pi, abs=1e-3)}


def test_a_hatch_whose_edges_do_not_close_is_named_and_not_guessed(dxf):
    def draw(doc, m):
        e = m.add_hatch().paths.add_edge_path()
        e.add_line((0, 0), (4, 0))
        e.add_line((4, 0), (4, 2))
        m.add_circle((10, 0), 1)

    out = ask(dxf(draw))
    assert out["total_area_m2"] == pytest.approx(math.pi, abs=1e-3)
    assert [(n["type"], n["count"]) for n in out["not_measured"]] == [("HATCH", 1)]
    assert "do not close" in out["not_measured"][0]["reason"]


# ---------- DXF: blocks ----------
def _room(doc):
    room = doc.blocks.new("ROOM")
    room.add_lwpolyline([(0, 0), (4, 0), (4, 2.5), (0, 2.5)], close=True)
    room.add_circle((1, 1), 0.5, dxfattribs={"layer": "COLUMN"})


def test_what_stands_in_a_block_is_measured_where_it_is_placed(dxf):
    def draw(doc, m):
        _room(doc)
        m.add_blockref("ROOM", (0, 0), dxfattribs={"layer": "A"})
        m.add_blockref("ROOM", (20, 0), dxfattribs={"layer": "B", "xscale": 2, "yscale": 3, "rotation": 30})
        m.add_blockref("ROOM", (60, 0), dxfattribs={"layer": "C", "xscale": -1})

    out = ask(dxf(draw))
    rows = {r["layer"]: r for r in out["by_layer"]}
    # a room is 10 m2, and 2 x 3 of it is 60; its column is 0.785 m2, and stays on its own layer
    assert [rows[k]["area_m2"] for k in "ABC"] == [pytest.approx(10), pytest.approx(60), pytest.approx(10)]
    assert rows["COLUMN"]["area_m2"] == pytest.approx(math.pi / 4 * (1 + 6 + 1), abs=1e-3)
    assert rows["B"]["length_m"] == pytest.approx(2 * (8 + 7.5), abs=1e-3)


def test_blocks_are_counted_by_name_and_layer_also_inside_others_and_in_rows(dxf):
    def draw(doc, m):
        _room(doc)
        door = doc.blocks.new("DOOR-900")
        door.add_line((0, 0), (0.9, 0))
        wing = doc.blocks.new("WING")
        wing.add_blockref("ROOM", (0, 0))
        wing.add_blockref("DOOR-900", (1, 0), dxfattribs={"layer": "DOORS"})
        m.add_blockref("WING", (0, 0), dxfattribs={"layer": "WEST"})
        m.add_blockref("WING", (50, 0), dxfattribs={"layer": "WEST", "rotation": 90})
        m.add_blockref("DOOR-900", (0, 90), dxfattribs={"layer": "DOORS", "row_count": 2, "column_count": 3, "row_spacing": 2,
                                                        "column_spacing": 2})

    out = ask(dxf(draw))
    assert {(b["name"], b["layer"]): (b["count"], b["inside_blocks"]) for b in out["blocks"]} == {
        ("WING", "WEST"): (2, 0), ("ROOM", "WEST"): (2, 2), ("DOOR-900", "DOORS"): (2 + 6, 2)}
    assert {r["layer"]: r["length_m"] for r in out["by_layer"]}["DOORS"] == pytest.approx(8 * 0.9)


def test_symbols_are_counted_when_the_drawing_has_no_unit(dxf):
    def draw(doc, m):
        lamp = doc.blocks.new("LAMP")
        lamp.add_attdef("NO", (0, 0))
        for x in range(7):
            m.add_blockref("LAMP", (x, 0), dxfattribs={"layer": "LIGHTS"})

    out = ask(dxf(draw, units=0))
    assert out["status"] == "success" and out["blocks"] == [{"name": "LAMP", "layer": "LIGHTS", "count": 7, "inside_blocks": 0}]


# ---------- DXF: what is not a quantity, and what must not be hidden ----------
def test_a_dimension_gives_its_size_and_is_not_added_to_the_length(dxf):
    def draw(doc, m):
        m.add_line((0, 0), (3, 0))
        m.add_linear_dim(base=(0, 2), p1=(0, 0), p2=(3, 0)).render()
        m.add_angular_dim_cra(center=(0, 0), radius=3, start_angle=0, end_angle=60, distance=1).render()

    out = ask(dxf(draw))
    rows = {r["type"]: r for r in out["measurements"]}
    assert rows["dimension"]["length_m"] == pytest.approx(3) and rows["angle"]["angle_deg"] == pytest.approx(60)
    assert out["total_length_m"] == pytest.approx(3) and out["entities_skipped"] == 0


def test_the_same_shape_drawn_twice_is_added_once_and_a_shape_in_a_shape_is_marked(dxf):
    def draw(doc, m):
        room = [(0, 0), (6, 0), (6, 4), (0, 4)]
        m.add_lwpolyline(room, close=True, dxfattribs={"layer": "WALL"})
        m.add_hatch(dxfattribs={"layer": "FLOOR"}).paths.add_polyline_path(room)
        m.add_circle((3, 2), 0.5, dxfattribs={"layer": "COLUMN"})

    out = ask(dxf(draw))
    assert out["total_area_m2"] == pytest.approx(24 + math.pi / 4, abs=1e-3) and out["outermost_area_m2"] == pytest.approx(24)
    assert {r["layer"]: r["area_m2"] for r in out["by_layer"]} == {"WALL": 24, "FLOOR": 24, "COLUMN": pytest.approx(math.pi / 4, abs=1e-3)}


def test_an_outline_drawn_shut_without_the_flag_has_an_area_and_the_ones_that_cannot_are_named(dxf):
    def draw(doc, m):
        m.add_lwpolyline([(0, 0), (2, 0), (2, 2), (0, 2), (0, 0)])
        m.add_lwpolyline([(10, 0), (12, 2), (12, 0), (10, 2)], close=True)      # crosses itself
        m.add_lwpolyline([(20, 0), (22, 0), (22, 2), (20, 2), (20, 0.05)])      # a gap of 5 cm
        m.add_polyline3d([(30, 0, 0), (31, 0, 0), (31, 1, 1)], close=True)      # not flat
        m.add_ray((0, 0), (1, 0))

    out = ask(dxf(draw))
    assert out["total_area_m2"] == pytest.approx(4)
    said = " | ".join(n["reason"] for n in out["not_measured"])
    assert all(word in said for word in ("runs through itself", "not closed", "does not lie flat", "no end"))
    assert out["entities_skipped"] == 4


def test_a_layer_filter_keeps_only_its_areas_and_a_height_gives_volumes(dxf):
    def draw(doc, m):
        m.add_lwpolyline([(0, 0), (6, 0), (6, 4), (0, 4)], close=True, dxfattribs={"layer": "Slab"})
        m.add_circle((20, 0), 2, dxfattribs={"layer": "TREES"})

    path = dxf(draw)
    plain = ask(path)
    assert "volumes" not in plain and "3" not in str(plain.get("height_m", ""))
    out = ask(path, area_layer_filter=["SLAB"], height_m=0.25)
    assert out["total_area_m2"] == pytest.approx(24) and out["total_volume_m3"] == pytest.approx(6)


# ---------- PDF ----------
def test_every_closed_outline_of_a_pdf_has_its_area_in_points(pdf):
    def draw(page):
        page.draw_rect(fitz.Rect(50, 50, 150, 100))                                                         # 100 x 50 = 5000
        shut(page, [(200, 50), (300, 50), (300, 110), (200, 110)])                                          # four lines: 6000
        shut(page, [(50, 200), (150, 200), (150, 250), (100, 250), (100, 300), (50, 300)])                  # an L: 7500
        page.draw_circle((400, 200), 50)                                                                    # 2500 pi
        for a, b in zip([(500, 50), (560, 50), (560, 90), (500, 90)], [(560, 50), (560, 90), (500, 90), (500, 50)]):
            page.draw_line(a, b)                                                                            # one by one: 2400
        page.draw_line((50, 400), (350, 400))                                                               # open: 300 long

    out = ask(pdf(draw), action="measure")
    assert sorted(a["area_pt2"] for a in out["areas"]) == [2400, 5000, 6000, 7500, pytest.approx(2500 * math.pi, rel=1e-3)]
    assert out["total_length_pt"] == 300
    scaled = ask(pdf(draw), action="measure", pdf_scale_factor=0.05)
    assert scaled["total_length_m"] == 15 and max(a["area_m2"] for a in scaled["areas"]) == pytest.approx(6.25 * math.pi, rel=1e-3)


def test_a_filled_shape_with_a_hole_loses_the_hole(pdf):
    def draw(page):
        shape = page.new_shape()
        shape.draw_rect(fitz.Rect(100, 100, 300, 200))
        shape.draw_rect(fitz.Rect(150, 125, 200, 175))
        shape.finish(fill=(0.8, 0.8, 0.8), color=None, even_odd=True)
        shape.commit()

    area = ask(pdf(draw), action="measure")["areas"][0]
    assert area["area_pt2"] == 200 * 100 - 50 * 50 and area["holes"] == 1


def test_a_full_first_page_does_not_hide_the_second(pdf):
    def many(page):
        for i in range(250):
            x, y = 20 + 15 * (i % 50), 20 + 20 * (i // 50)
            page.draw_rect(fitz.Rect(x, y, x + 10, y + 10))

    out = ask(pdf(many, lambda page: page.draw_rect(fitz.Rect(100, 100, 300, 200))), action="measure")
    assert [p["closed_shapes"] for p in out["pages"]] == [250, 1]
    assert [a["area_pt2"] for a in out["areas"] if a["page"] == 2] == [20000]
    assert out["total_area_pt2"] == 250 * 100 + 20000
    assert ask(pdf(many, many), action="measure", max_rows=10)["pages"][0]["rows_cut_short"] is True


def test_room_sizes_are_read_and_tile_sizes_are_not(pdf):
    def draw(page):
        page.insert_text((100, 100), "BEDROOM 1")
        page.insert_text((100, 115), "4.00 X 3.60")
        page.insert_text((300, 100), "Kitchen & Dining (3.15m x 3.85m)")
        page.insert_text((100, 300), "Floor tiles 600x600mm, door 900x2100mm, plot 450.00 X 380.00")

    out = ask(pdf(draw), action="measure")
    assert [(r["name"], r["area_m2"], r["perimeter_m"]) for r in out["rooms"]] == [
        ("BEDROOM 1", 14.4, 15.2), ("Kitchen & Dining", 12.13, 14.0)]
    assert out["net_room_area_m2"] == pytest.approx(26.53)


# ---------- the sheet and its scale ----------
def _plan(scale_text, texts, box=(100, 100, 270.08, 213.39)):
    # at 1:100 a millimetre on paper is 0.1 m: 170.08 by 113.39 points are 60 by 40 mm, a room of 6 by 4 m
    def draw(page):
        page.draw_rect(fitz.Rect(*box))
        for (x, y), text in texts.items():
            page.insert_text((x, y), text, fontsize=8)
        page.insert_text((700, 570), scale_text, fontsize=8)
    return draw


GOOD = {(175, 97): "6000", (274, 160): "4000"}


def test_square_metres_when_the_scale_agrees_with_the_dimensions(pdf):
    out = ask(pdf(_plan("SCALE 1:100", GOOD)), action="sheet", dimension_unit="mm")
    assert out["scale"]["status"] == "confirmed" and out["scale"]["stated"] == ["1:100"]
    assert out["areas_m2"]["shapes"][0]["area_m2"] == pytest.approx(24.0, abs=0.01)
    # an L-shaped room at 1:50: 283.46 points are 5 m; 5 x 5 less 2 x 3 is 19 m2
    p = 283.4646 / 5

    def corner(page):
        shut(page, [(100, 100), (100 + 5 * p, 100), (100 + 5 * p, 100 + 2 * p), (100 + 3 * p, 100 + 2 * p), (100 + 3 * p, 100 + 5 * p),
                    (100, 100 + 5 * p)])
        page.insert_text((100 + 2.4 * p, 97), "5.00", fontsize=8)
        page.insert_text((600, 570), "1 : 50", fontsize=8)

    out = ask(pdf(corner), action="sheet", dimension_unit="m")
    assert out["scale"]["status"] == "confirmed", out["scale"]
    assert out["areas_m2"]["shapes"][0]["area_m2"] == pytest.approx(19.0, abs=0.01)


@pytest.mark.parametrize("scale_text,texts,settings,status,why", [
    ("SCALE 1:200", GOOD, {"dimension_unit": "mm"}, "unconfirmed", "does not agree"),
    ("SCALE 1:100", GOOD, {"dimension_unit": "cm"}, "unconfirmed", "does not agree"),
    ("SCALE 1:100", GOOD, {}, "not checked", "unit of the dimensions was not given"),
    ("PLAN", GOOD, {"dimension_unit": "mm"}, "not checked", "prints no scale"),
    ("1:100 AND 1:5", GOOD, {"dimension_unit": "mm"}, "not checked", "more than one scale"),
    ("SCALE 1:100", {}, {"dimension_unit": "mm"}, "not checked", "no dimension"),
])
def test_no_square_metres_when_the_scale_does_not_hold(pdf, scale_text, texts, settings, status, why):
    out = ask(pdf(_plan(scale_text, texts)), action="sheet", **settings)
    assert out["scale"]["status"] == status and out["areas_m2"]["worked"] is False
    assert why in out["scale"]["reason"] and "shapes" not in out["areas_m2"]


def test_a_door_number_spoils_the_check_until_the_caller_names_the_dimensions_or_the_zone(pdf):
    path = pdf(_plan("SCALE 1:100", {**GOOD, (180, 160): "12", (400, 400): "3"}))
    assert ask(path, action="sheet", dimension_unit="mm")["scale"]["status"] == "unconfirmed"
    named = ask(path, action="sheet", dimension_unit="mm", dimensions=["6000", "4000"])
    assert named["scale"]["status"] == "confirmed" and named["areas_m2"]["shapes"][0]["area_m2"] == pytest.approx(24.0, abs=0.01)
    zone = ask(path, action="sheet", dimension_unit="mm", zone=[90, 80, 300, 220], dimensions=["6000"])
    assert zone["scale"]["status"] == "confirmed" and {t["text"] for t in zone["texts"]} == {"6000", "4000", "12"}
    assert "does not hold the text" in ask(path, action="sheet", dimension_unit="mm", dimensions=["7000"])["error"]


@pytest.mark.parametrize("turned", [90, 180, 270])
def test_a_turned_sheet_is_read_as_it_is_seen(pdf, turned):
    out = ask(pdf(_plan("SCALE 1:100", GOOD), turned=turned), action="sheet", dimension_unit="mm")
    assert out["page_size_pt"] == ([842, 595] if turned == 180 else [595, 842])
    assert out["scale"]["status"] == "confirmed" and out["areas_m2"]["shapes"][0]["area_m2"] == pytest.approx(24.0, abs=0.01)
    box = out["shapes"][0]["bbox_pt"]
    assert (box[2] - box[0] > box[3] - box[1]) is (turned == 180)


# ---------- refusals ----------
def test_a_drawing_with_no_unit_is_refused_with_its_size_and_read_when_the_unit_is_given(dxf):
    path = dxf(lambda d, m: m.add_lwpolyline([(0, 0), (6000, 0), (6000, 4000), (0, 4000)], close=True), units=0)
    out = ask(path)
    assert out["status"] == "error" and "declares no unit" in out["error"] and out["size_in_drawing_units"] == [6000, 4000]
    out = ask(path, drawing_unit="mm")
    assert out["total_area_m2"] == pytest.approx(24) and out["unit_from"] == "caller"


@pytest.mark.parametrize("given,said", [
    (None, "No file_path"), ({}, "No file_path"), ({"file_path": "   "}, "No file_path"), ("  ", "No file_path"), (12345, "not 12345"),
    ([], "not []"), ({"file_path": 7}, "not 7"), ({"file_path": ["a.dxf"]}, "the program's to say"), ({"file_path": True}, "the program's to say"),
    ({"file_path": "missing.dxf"}, "not found"), ({"file_path": "plan.DWG"}, "DWG is not supported. Export DXF or PDF"),
])
def test_a_call_without_a_drawing_is_refused(given, said):
    out = asyncio.run(DrawingQTOBlock().process(by_the_program(given)))
    assert out["status"] == "error" and said in out["error"]


@pytest.mark.parametrize("settings,said", [
    ({"unit_scale": 0}, "more than 0"), ({"unit_scale": "2"}, "must be a number"), ({"unit_scale": float("nan")}, "must be a number"),
    ({"min_area_m2": -1}, "0 or more"), ({"area_layer_filter": "WALL"}, "list of names"), ({"area_layer_filter": ["NOPE"]}, "no layer nope"),
    ({"drawing_unit": "cubits"}, "must be one of"), ({"height_m": -3}, "more than 0"), ({"action": "guess"}, "must be one of"),
    ({"action": 5}, "must be one of"), ({"page": 1}, "is a setting for a PDF"), ({"action": "markups"}, "this is a DXF"), ({"max_rows": 0}, "1 or more"),
])
def test_a_wrong_setting_is_refused_with_the_reason(dxf, settings, said):
    out = ask(dxf(lambda d, m: m.add_circle((0, 0), 1)), **settings)
    assert out["status"] == "error" and said in out["error"]


@pytest.mark.parametrize("settings,said", [
    ({"page": 9}, "there is no page 9"), ({"page": 0}, "1 or more"), ({"page": "1"}, "whole number"), ({"zone": [1, 2, 3]}, "four numbers"),
    ({"zone": [300, 0, 10, 10]}, "x1 more than x0"), ({"dimension_unit": "inch"}, "must be one of"), ({"dimensions": []}, "empty list"),
    ({"dimensions": "6000"}, "list of names"), ({"height_m": 3}, "no setting height_m"),
])
def test_a_wrong_setting_of_a_sheet_is_refused(pdf, settings, said):
    out = ask(pdf(_plan("SCALE 1:100", GOOD)), action="sheet", **settings)
    assert out["status"] == "error" and said in out["error"]


def test_a_drawing_with_nothing_to_measure_is_no_success(dxf, pdf, tmp_path):
    assert "is empty" in ask(dxf(lambda d, m: None))["error"]
    assert "holds only 1 TEXT" in ask(dxf(lambda d, m: m.add_text("PLAN")), action="measure")["error"]
    assert "nothing to measure" in ask(pdf(lambda p: p.insert_text((50, 50), "GENERAL NOTES")), action="measure")["error"]
    assert ask(pdf(lambda p: None))["status"] == "error"
    for name, body in (("bad.dxf", b"this is no drawing"), ("bad.pdf", b"this is no drawing"), ("none.dxf", b""), ("a.png", b"x")):
        (tmp_path / name).write_bytes(body)
        assert ask(tmp_path / name)["status"] == "error", name


def _scan(page):
    doc = fitz.open()
    inner = doc.new_page(width=842, height=595)
    inner.insert_text((100, 100), "BEDROOM 1 4.00 X 3.60", fontsize=20)
    page.insert_image(page.rect, stream=inner.get_pixmap(dpi=100).tobytes("png"))


@pytest.mark.parametrize("action", ["read", "measure", "title_block"])
def test_a_scan_without_tesseract_is_refused_in_plain_words(pdf, monkeypatch, action):
    from block_registry.drawing_qto.drawtakeoff import scan

    monkeypatch.setattr(scan, "available", lambda: False)
    out = ask(pdf(_scan), action=action)
    assert out["status"] == "error" and "tesseract" in out["error"] and "not installed" in out["error"]


@pytest.mark.parametrize("action", ["sheet", "tables"])
def test_a_scan_has_no_scale_and_no_table(pdf, action):
    out = ask(pdf(_scan), action=action)
    assert out["status"] == "error" and "scan" in out["error"]


@pytest.mark.parametrize("size,dpi", [((595, 842), 300), ((2384, 1684), 200), ((3370, 2384), 200), ((14400, 14400), None)])
def test_a_page_is_read_at_a_size_its_letters_can_be_read_at_and_in_parts_that_fit_the_memory(size, dpi):
    """An A1 sheet was drawn at 88 dots per inch to save memory, and a sixth of its words were lost."""
    from block_registry.drawing_qto.drawtakeoff import Refused, scan

    if dpi is None:
        with pytest.raises(Refused, match="too large"):
            scan.dpi_for(*size)
    else:
        assert scan.dpi_for(*size) == dpi
        parts = scan.parts_of(*size, dpi)
        assert sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in parts) == pytest.approx(size[0] * size[1])
        for x0, y0, x1, y1 in parts:
            wide, high = (min(x1 + scan.OVERLAP, size[0]) - max(x0 - scan.OVERLAP, 0)), (min(y1 + scan.OVERLAP, size[1]) - max(y0 - scan.OVERLAP, 0))
            assert wide * high * (dpi / 72) ** 2 <= scan.MOST_PIXELS


def test_a_stretched_dynamic_block_is_counted_under_the_name_it_was_placed_by(dxf):
    def draw(doc, m):
        door = doc.blocks.new("DOOR")
        door.add_line((0, 0), (1, 0))
        doc.appids.add("AcDbBlockRepBTag")
        wide = doc.blocks.new("*U7")  # what CAD writes when one DOOR is stretched to 1.5 m
        wide.add_line((0, 0), (1.5, 0))
        wide.block_record.set_xdata("AcDbBlockRepBTag", [(1070, 1), (1005, door.block_record_handle)])
        m.add_blockref("DOOR", (0, 0))
        m.add_blockref("*U7", (0, 5))

    out = ask(dxf(draw))
    assert out["blocks"] == [{"name": "DOOR", "layer": "0", "count": 2, "inside_blocks": 0}] and out["total_length_m"] == 2.5


def test_a_block_that_is_not_there_and_another_drawing_are_named(dxf):
    def draw(doc, m):
        m.add_line((0, 0), (1, 0))
        m.add_blockref("LOST", (0, 0))
        doc.add_xref_def("site.dxf", "SITE")
        m.add_blockref("SITE", (0, 0))

    out = ask(dxf(draw))
    said = {n["reason"] for n in out["not_measured"]}
    assert said == {"block 'LOST' is not in the file", "'SITE' is another drawing, which is not in this file"}


def test_a_drawing_the_store_keeps_encrypted_is_read(dxf, tmp_path, monkeypatch):
    fernet = pytest.importorskip("cryptography.fernet")
    from app.core.file_crypto import write_document

    plain = dxf(lambda d, m: m.add_line((0, 0), (3, 4))).read_bytes()
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", fernet.Fernet.generate_key().decode())
    write_document(str(tmp_path / "kept.dxf"), plain)
    assert b"LINE" not in (tmp_path / "kept.dxf").read_bytes()
    assert ask(tmp_path / "kept.dxf")["total_length_m"] == 5


# ---------- found by a second pair of eyes ----------
def test_a_dxf_cut_short_is_called_that_and_not_empty(dxf):
    """Cut in the middle of its rooms it was called a drawing with an empty model space."""
    def rooms(_doc, space):
        for i in range(400):
            space.add_lwpolyline([(0, 5 * i), (4, 5 * i), (4, 5 * i + 3), (0, 5 * i + 3)], close=True)

    path = dxf(rooms)
    whole = path.read_bytes()
    assert ask(path)["total_area_m2"] == 4800.0  # 400 rooms of 4 by 3
    middle = whole.index(b"LWPOLYLINE", len(whole) - (len(whole) - whole.index(b"\nENTITIES")) // 2)
    for end in (middle, middle + 700, len(whole) // 4):
        path.write_bytes(whole[:end])
        out = ask(path)
        assert out["status"] == "error" and "cut short" in out["error"]
    path.write_bytes(whole[:-12])  # only the end mark is lost: every room is there, and the damage is told
    out = ask(path)
    assert out["total_area_m2"] == 4800.0 and "damaged" in " ".join(out["notes"])


def test_a_pdf_cut_short_is_refused_not_read_in_part(pdf):
    """Its lines were still measured and the room it writes was gone, without a word."""
    def draw(page):
        page.draw_rect(fitz.Rect(100, 100, 300, 200))
        page.insert_text((120, 150), "BEDROOM 4.00 X 3.60")

    path = pdf(draw)
    whole = path.read_bytes()
    assert (ask(path)["areas_count"], ask(path)["net_room_area_m2"]) == (1, 14.4)
    for part in (0.3, 0.6, 0.9):
        path.write_bytes(whole[: int(len(whole) * part)])
        assert ask(path)["status"] == "error", part


@pytest.mark.parametrize("text,rooms", [
    ("غرفة نوم 4.00 x 3.60", [("غرفة نوم", 14.4)]),
    ("Küche 3.20 x 2.50 m", [("Küche", 8.0)]),
    ("Спальня 4.00 × 3.60 Кухня 3.00 × 2.50", [("Спальня", 14.4), ("Кухня", 7.5)]),
    ("BEDROOM 1  4.00 X 3.60  600x600 TILE", [("BEDROOM 1", 14.4)]),
])
def test_a_room_is_a_room_in_any_language(text, rooms):
    """An Arabic or a Russian name was no name, so the room was missing; "Küche" was read as "che"."""
    from block_registry.drawing_qto.drawtakeoff.pdf import rooms as read_rooms

    assert [(r["name"], r["area_m2"]) for r in read_rooms(text)] == rooms
