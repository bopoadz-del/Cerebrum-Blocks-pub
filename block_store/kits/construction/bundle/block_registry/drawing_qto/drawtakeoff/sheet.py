"""One page of a PDF drawing as facts: its texts with their places, and its printed scale checked against its own
dimensions. Square metres are given only when they agree.

A scale is only ever the one the sheet prints, and the unit of its dimensions is only ever the one the caller gives, who
reads it in the sheet's notes. With either missing no check is made, and the answer says which.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from typing import Any

from . import scan
from .checks import Refused
from .pdf import PageShapes, is_picture, opened, page_of, spans

#: A written dimension and the edge it stands at agree when they differ by no more than this, in percent.
AGREE_PCT = 2.0
MM_PER_PT = 25.4 / 72.0
MM_PER_UNIT = {"mm": 1.0, "cm": 10.0, "m": 1000.0}
MOST_ROWS = 2000

_SCALE = re.compile(r"(?<![\d.,:])1\s*:\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?![\d.,:])")
_PLAIN = re.compile(r"\d+(?:\.\d+)?")
_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+")


def stated_scales(texts: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every 1:N the texts print, with where it stands."""
    out = []
    for item in texts:
        for m in _SCALE.finditer(str(item["text"])):
            n = float(m.group(1).replace(",", ""))
            if n > 0:
                out.append({"scale": f"1:{n:g}", "denominator": n, "text": item["text"], "bbox": item["bbox"]})
    return out


def _value(text: str, unit: str) -> float | None:
    """A text that is one number and nothing else. "3,400" is read as 3400 in mm and cm; in metres it could as well be
    3.4, so it is not used there."""
    text = text.strip()
    if _PLAIN.fullmatch(text):
        return float(text)
    if unit != "m" and _THOUSANDS.fullmatch(text):
        return float(text.replace(",", ""))
    return None


def _centre(box: Sequence[float]) -> tuple[float, float]:
    return (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0


def in_zone(items: Iterable[dict[str, Any]], zone: Sequence[float] | None, box: str = "bbox") -> list[dict[str, Any]]:
    """The items whose middle lies in the zone; all of them when there is none."""
    if zone is None:
        return list(items)
    return [i for i in items if zone[0] <= _centre(i[box])[0] <= zone[2] and zone[1] <= _centre(i[box])[1] <= zone[3]]


def check_scale(edges: Sequence[tuple[Any, Any]], texts: Sequence[dict[str, Any]], unit: str | None,
                scale_texts: Sequence[dict[str, Any]] | None = None, named: Sequence[str] | None = None) -> dict[str, Any]:
    """The printed scale against the written dimensions.

    ``edges``: the straight edges drawn, each two points. Each text that is one number is set against the edge whose middle
    is nearest to it. "confirmed" when every pair agrees, "unconfirmed" when one does not, "not checked" with the reason
    when there is nothing to check. ``named``: the only texts that are dimensions, when the caller has told them from grid
    marks and door numbers."""
    scales = stated_scales(texts if scale_texts is None else scale_texts)
    stated = sorted({s["scale"] for s in scales})
    out: dict[str, Any] = {"stated": stated, "agree_within_pct": AGREE_PCT}

    def unchecked(why: str) -> dict[str, Any]:
        return {**out, "status": "not checked", "reason": why}

    if not stated:
        return unchecked("the sheet prints no scale")
    if len(stated) > 1:
        return unchecked("the sheet prints more than one scale; give the zone of one view")
    if unit is None:
        return unchecked("the unit of the dimensions was not given (dimension_unit: one of " + ", ".join(MM_PER_UNIT) + ")")
    numbers = [(t, v) for t in texts if (v := _value(str(t["text"]), unit)) and (named is None or t["text"].strip() in named)]
    if not numbers:
        return unchecked("no dimension is written on it")
    if not edges:
        return unchecked("it has no straight edge to measure")
    denominator = scales[0]["denominator"]
    known = [(math.dist(a, b), ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)) for a, b in edges]
    pairs = []
    for item, value in numbers:
        box, middle = item["bbox"], _centre(item["bbox"])
        # a tick or an arrow is shorter than the figure it belongs to and is no edge
        longer = [k for k in known if k[0] > max(box[2] - box[0], box[3] - box[1])] or known
        length, _ = min(longer, key=lambda k: math.dist(k[1], middle))
        said, measured = value * MM_PER_UNIT[unit], length * MM_PER_PT * denominator
        pairs.append({"dimension_text": item["text"], "bbox": box, "stated_mm": round(said, 1), "measured_mm": round(measured, 1),
                      "diff_pct": round(abs(measured - said) / said * 100.0, 2)})
    if any(p["diff_pct"] > AGREE_PCT for p in pairs):
        return {**out, "status": "unconfirmed", "pairs": pairs,
                "reason": "a number does not agree with the edge nearest to it. When it is no dimension (a grid mark, a door "
                          "number), give dimensions, the texts that are, or a zone"}
    return {**out, "status": "confirmed", "pairs": pairs, "metres_per_pt": MM_PER_PT * denominator / 1000.0}


def sheet(path: str, *, page: int = 1, dimension_unit: str | None = None, zone: list[float] | None = None,
          dimensions: list[str] | None = None, max_page_bytes: int | None = None) -> dict[str, Any]:
    """The texts, shapes, scale check and square metres of one page."""
    with opened(path) as doc:
        seen = page_of(doc, page)
        texts = [{"text": s["text"].strip(), "bbox": [round(s[k], 2) for k in ("x0", "y0", "x1", "y1")]} for s in spans(seen)]
        drawn = PageShapes(seen, *([max_page_bytes] if max_page_bytes is not None else []))
        size = [round(seen.rect.width, 2), round(seen.rect.height, 2)]
        picture = is_picture(seen)
        dense = drawn.too_dense
    if not texts and not drawn.shapes and not drawn.lines and not dense:
        raise Refused(("This page is a scan: a picture with no text and no lines in it, so nothing on it can be measured."
                       if picture else "The page is empty."), page=page)
    here = in_zone(texts, zone)
    shapes = in_zone(drawn.shapes, zone, "bbox_pt")
    if dimensions is not None:
        if missing := [d for d in dimensions if d not in {t["text"] for t in here}]:
            raise Refused(f"The {'zone' if zone else 'page'} does not hold the text {', '.join(map(repr, missing))}.")
        if unread := [d for d in dimensions if dimension_unit and _value(d, dimension_unit) is None]:
            raise Refused(f"{', '.join(map(repr, unread))} is not a plain number, so it cannot be checked as a dimension.")
    edges = [(a, b) for s in shapes for a, b in zip(s["_corners"], s["_corners"][1:] + s["_corners"][:1])]
    edges += [(x["start"], x["end"]) for x in drawn.lines if x["type"] == "line"
              and (zone is None or in_zone([{"bbox": [*x["start"], *x["end"]]}], zone))]
    scale = check_scale(edges, here, dimension_unit, here if stated_scales(here) else texts, dimensions)
    if dense:
        scale = {**scale, "status": "not checked", "reason": "the page's drawing instructions are too many to measure; give a "
                                                             "higher max_page_bytes"}
        scale.pop("metres_per_pt", None)
    if scale["status"] == "confirmed":
        k = scale["metres_per_pt"]
        rows = [{"type": s["type"], "bbox_pt": s["bbox_pt"], "area_pt2": s["area_pt2"], "area_m2": round(s["_area"] * k * k, 4),
                 **({"holes": s["holes"]} if s.get("holes") else {})} for s in sorted(shapes, key=lambda s: -s["_area"])]
        areas: dict[str, Any] = {"worked": True, "metres_per_pt": k, "shapes": rows[:MOST_ROWS]}
    else:
        areas = {"worked": False, "reason": f"the scale is {scale['status']} ({scale['reason']}), so no square metres are given"}
    return {"status": "success", "page": page, "page_size_pt": size, "zone": zone, "texts": here[:MOST_ROWS], "scale": scale,
            "shapes": [{k: v for k, v in s.items() if not k.startswith("_")} for s in shapes[:MOST_ROWS]], "areas_m2": areas,
            "rows_cut_short": max(len(here), len(shapes)) > MOST_ROWS,
            **({"note": scan.NO_TESSERACT if not scan.available() else "This page is mostly a picture; its texts were not read."}
               if picture else {})}
