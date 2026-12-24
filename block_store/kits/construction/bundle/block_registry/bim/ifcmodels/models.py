"""Models of a project: what one holds, what stands in a box, what changed between two versions, what a folder holds.

An IFC model is read by the bim_extractor block's code and a drawing in PDF by the drawing_qto block's; both stand in their
own folders beside this block's. A DWG is not read.
"""

from __future__ import annotations

import contextlib
import os
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from .needs import code_of

_ifc = code_of("bim_extractor", "ifcread")
ModelError, boxes, extract, global_id = _ifc.ModelError, _ifc.boxes, _ifc.extract, _ifc.global_id
NotOneCall, one_call = _ifc.NotOneCall, _ifc.one_call
number, of_types, opened_model, refusal = _ifc.number, _ifc.of_types, _ifc.opened_model, _ifc.refusal

DWG_NOT_SUPPORTED = "DWG is not supported. Export an IFC model from your CAD software, or DXF or PDF for a drawing."
#: How many rows of one kind an answer holds; its counts are always over all of them.
MOST_ROWS = 500


def _read_file(data: dict[str, Any]) -> Any:
    path = data.get("file_path")
    if isinstance(path, str) and path.strip().lower().endswith(".dwg"):
        raise ModelError(DWG_NOT_SUPPORTED, format="dwg", client_error_status=415)
    return path


def _say(element: Any) -> dict[str, Any]:
    return {"id": global_id(element), "ifc_type": element.is_a(), "name": getattr(element, "Name", None) or ""}


#: What a folder may hold for a BIM manager, by extension.
SUPPORTED_FORMATS = {".ifc": "bim_model", ".dxf": "cad_exchange", ".pdf": "drawing_pdf", ".rvt": "revit_model", ".nwd": "navisworks",
                     ".xlsx": "schedule", ".csv": "data_export"}
ACTIONS = ("index_folder", "parse_ifc", "extract_dwg_metadata", "process_pdf", "get_elements", "spatial_query", "compare_versions")


#: What each action takes. Anything else is refused by its name.
TAKES = {
    "index_folder": ("folder_path", "project_id"), "parse_ifc": ("file_path", "element_types"), "extract_dwg_metadata": ("file_path",),
    "process_pdf": ("file_path",), "get_elements": ("file_path", "element_type", "properties"),
    "spatial_query": ("file_path", "bbox", "timeout_s", "element_types"), "compare_versions": ("old_version", "new_version"),
}
#: Names of one field: a Store that is handed a bare text puts the path under ``text``.
#: What only the program can say.
PLACES = {"file_path": "", "folder_path": "", "old_version": "", "new_version": ""}
SAME = (("file_path", "path", "text", "input", "url"), ("bbox", "bounding_box"))


def gather(inside: Any, beside: Any) -> tuple[Any, dict[str, Any]]:
    """``(action, inputs)`` of a call. ``inside`` is the input, a model's path or an object, and may be what a request sent;
    ``beside`` is what the product says. Where the two differ the call is refused."""
    if isinstance(inside, (str, os.PathLike)):
        inside = {"file_path": inside}
    elif inside is not None and not isinstance(inside, dict):
        raise ModelError(f"The input must be a model's path or an object with file_path, not {inside!r}.")
    try:
        given = one_call(inside, beside, ("action", *(name for names in TAKES.values() for name in names)), SAME, PLACES)
    except NotOneCall as exc:
        raise ModelError(f"{exc}.") from None
    return given.pop("action", None), given


def answer(action: Any, data: dict[str, Any], *, plain: Callable[[str], Any] = contextlib.nullcontext,
           read_drawing: Callable[[Any], dict[str, Any]] | None = None) -> dict[str, Any]:
    """One action with its inputs. ``plain``: a context that gives the path of a plain copy of a file. ``read_drawing``: what
    reads a PDF drawing, when it is not the drawing_qto block beside this one."""
    do = {"index_folder": _index_folder, "parse_ifc": _parse, "extract_dwg_metadata": _dwg, "get_elements": _get_elements,
          "spatial_query": _spatial_query, "compare_versions": _compare}
    if action not in ACTIONS or not isinstance(action, str):
        return {"status": "error", "error": f"Unknown action: {action!r}. Valid actions: {', '.join(ACTIONS)}.", "valid_actions": list(ACTIONS)}
    strange = sorted(k for k in data if k not in TAKES[action])
    if strange:
        return {"status": "error", "error": f"{action} does not take {', '.join(strange)}; it takes {', '.join(TAKES[action])}."}
    try:
        return _pdf(data, read_drawing) if action == "process_pdf" else do[action](data, plain)
    except ModelError as exc:
        return refusal(exc)


# ---------- one model ----------
def _parse(data: dict[str, Any], plain: Any, most_rows: int = MOST_ROWS) -> dict[str, Any]:
    """A model's elements with their properties; ``element_types`` keeps some types and their subtypes."""
    types = data.get("element_types")
    if types is not None and not types:
        raise ModelError("element_types is an empty list. Name IFC types such as IfcWall, or leave it out for all of them.")
    read = extract(_read_file(data), run_clash_detection=False, max_rows=most_rows, max_elements=1_000_000, element_types=types, plain=plain)
    if read.get("status") != "success":
        return read
    return {
        "status": "success", "file": data["file_path"], "schema": read["ifc_schema"], "units": read["units"], "project": read["project_info"],
        "count": read["element_count"], "count_by_category": {c: q["count"] for c, q in read["quantities"].items()},
        "elements": read["building_elements"], "elements_cut_short": read["building_elements_truncated"], "other_elements": read["other_elements"],
        "building_element_count": read["building_element_count"], "notes": read["notes"], "file_numbering": read["file_numbering"],
        "element_types_filter": sorted(types) if types is not None else None,
    }


def _get_elements(data: dict[str, Any], plain: Any) -> dict[str, Any]:
    """The elements of one type, and of those only the ones whose properties have the values asked for."""
    kind = data.get("element_type")
    if not isinstance(kind, str) or not kind.strip():
        raise ModelError("element_type must be an IFC type such as IfcWall.")
    wanted = data.get("properties") or {}
    if not isinstance(wanted, dict):
        raise ModelError('properties must name the values looked for: {"<property set>.<property>": <value>}.')
    read = _parse({**data, "element_types": [kind]}, plain, most_rows=1_000_000 if wanted else MOST_ROWS)
    if read.get("status") == "success" and wanted:
        matching = [e for e in read["elements"] if all(e.get("properties", {}).get(k, e.get(k)) == v for k, v in wanted.items())]
        read.update(elements=matching[:MOST_ROWS], elements_cut_short=len(matching) > MOST_ROWS, count_with_properties=len(matching))
    return read


def _spatial_query(data: dict[str, Any], plain: Any) -> dict[str, Any]:
    """The elements whose own box meets the box asked for, both in metres of the model's world."""
    box = data.get("bbox") if data.get("bbox") is not None else data.get("bounding_box")
    if not isinstance(box, (list, tuple)) or len(box) != 6:
        raise ModelError("bbox must be six numbers [xmin, ymin, zmin, xmax, ymax, zmax] in metres.")
    box = [number(v, "each number of bbox", least=float("-inf")) for v in box]
    if any(box[i] > box[i + 3] for i in range(3)):
        raise ModelError("bbox has a minimum that is more than its maximum.")
    seconds = number(data.get("timeout_s", 60.0), "timeout_s", least=0.001)
    numbering: dict[str, int] = {}
    with opened_model(_read_file(data), plain, numbering) as model:
        asked = of_types(model, data["element_types"] if data.get("element_types") is not None else ["IfcElement"])
        asked = [e for e in asked if not e.is_a("IfcFeatureElement")]
        stood, shapeless, timed_out = boxes(model, asked, seconds)
        if timed_out:
            raise ModelError(f"The model is too large to look through in {seconds:g} seconds: name element_types, or give a higher timeout_s.")
        hits = [e for e, b in stood if all(b[i] <= box[i + 3] and b[i + 3] >= box[i] for i in range(3))]
        by_type: dict[str, dict[str, Any]] = {}
        for element in hits:
            entry = by_type.setdefault(element.is_a(), {"count": 0, "ids": []})
            entry["count"] += 1
            if entry["count"] <= MOST_ROWS:
                entry["ids"].append(global_id(element))
        return {"status": "success", "bbox": box, "unit": "metre", "elements_considered": len(asked), "elements_without_geometry": shapeless,
                "match_count": len(hits), "matches_by_type": by_type, "file_numbering": numbering}


# ---------- two versions ----------
def _compare(data: dict[str, Any], plain: Any) -> dict[str, Any]:
    """Every element of two versions, by its own id: how many of each type, which were added, which were taken away."""
    sides, numberings = {}, {"old_version": {}, "new_version": {}}
    for side in ("old_version", "new_version"):
        path = data.get(side)
        if path is None or (isinstance(path, str) and not path.strip()):
            raise ModelError("Both old_version and new_version are needed: the paths of two IFC models.")
        try:
            with opened_model(_read_file({"file_path": path}), plain, numberings[side]) as model:
                found = [e for e in of_types(model, ["IfcElement", "IfcSpace", "IfcBuildingStorey"]) if not e.is_a("IfcFeatureElement")]
                sides[side] = {global_id(e): _say(e) for e in found}
        except ModelError as exc:
            raise ModelError(f"{side}: {exc}", **exc.facts) from exc
        if not sides[side]:
            raise ModelError(f"{side}: the model holds no element, so there is nothing to compare.")
    old, new = sides["old_version"], sides["new_version"]
    added, removed = [new[i] for i in new if i not in old], [old[i] for i in old if i not in new]
    changed = [{"id": i, "old": {k: old[i][k] for k in ("ifc_type", "name")}, "new": {k: new[i][k] for k in ("ifc_type", "name")}}
               for i in old if i in new and old[i] != new[i]]
    before, after = Counter(e["ifc_type"] for e in old.values()), Counter(e["ifc_type"] for e in new.values())
    notes = ["Elements are matched by their IFC id. A change of shape, place or quantity is not looked for."]
    if not set(old) & set(new):
        notes.append("The two models have no id in common: they may be two different models, or the exporter gave every element a new id.")
    return {
        "status": "success", "old_version": data["old_version"], "new_version": data["new_version"],
        "old_count": len(old), "new_count": len(new), "difference": len(new) - len(old),
        "change_percent": round((len(new) - len(old)) / len(old) * 100, 2),
        "by_type": {t: {"old": before[t], "new": after[t], "difference": after[t] - before[t]} for t in sorted(before | after)},
        "added_count": len(added), "removed_count": len(removed), "changed_count": len(changed), "unchanged_count": len(old) - len(removed) - len(changed),
        "added": added[:MOST_ROWS], "removed": removed[:MOST_ROWS], "renamed_or_retyped": changed[:MOST_ROWS],
        "rows_cut_short": max(len(added), len(removed), len(changed)) > MOST_ROWS, "notes": notes, "file_numbering": numberings,
    }


# ---------- a folder ----------
def _index_folder(data: dict[str, Any], plain: Any) -> dict[str, Any]:
    """The BIM files of a folder, and what each IFC model holds. Nothing is kept: the answer is the index."""
    folder = data.get("folder_path")
    if not isinstance(folder, str) or not folder.strip() or "\0" in folder or not os.path.isdir(folder):
        raise ModelError(f"folder_path must be the path of a folder, not {folder!r}.")
    files: list[dict[str, Any]] = []
    not_supported: list[dict[str, str]] = []
    for entry in sorted(os.scandir(folder), key=lambda e: e.name):
        ext = os.path.splitext(entry.name)[1].lower()
        if not entry.is_file():
            continue
        if ext == ".dwg":
            not_supported.append({"name": entry.name, "error": DWG_NOT_SUPPORTED})
        if ext not in SUPPORTED_FORMATS:
            continue
        stat = entry.stat()
        info = {"name": entry.name, "path": entry.path, "type": SUPPORTED_FORMATS[ext], "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()}
        if ext == ".ifc":
            info.update(_heading(entry.path, plain))
        files.append(info)
    if not files and not not_supported:
        raise ModelError(f"The folder holds no file of a kind this block knows ({', '.join(SUPPORTED_FORMATS)}).")
    return {"status": "success", "project_id": data.get("project_id"), "folder": folder, "indexed": len(files), "files": files,
            "by_type": dict(Counter(f["type"] for f in files)), "not_read": [f["name"] for f in files if f.get("error")],
            "not_supported": not_supported}


def _heading(path: str, plain: Any) -> dict[str, Any]:
    """What a model says of itself, or why it could not be read."""
    try:
        with opened_model(path, plain) as model:
            first = {kind: next(iter(model.by_type(kind)), None) for kind in ("IfcProject", "IfcSite", "IfcBuilding")}
            counts = Counter(e.is_a() for e in model.by_type("IfcElement") if not e.is_a("IfcFeatureElement"))
            return {"schema": model.schema, "project_name": getattr(first["IfcProject"], "Name", None), "site_name": getattr(first["IfcSite"], "Name", None),
                    "building_name": getattr(first["IfcBuilding"], "Name", None), "element_counts": dict(sorted(counts.items())),
                    "total_elements": sum(counts.values())}
    except ModelError as exc:
        return {"error": str(exc)}


# ---------- what other formats get ----------
def _dwg(data: dict[str, Any], plain: Any) -> dict[str, Any]:
    raise ModelError(DWG_NOT_SUPPORTED, format="dwg", client_error_status=415)


def _pdf(data: dict[str, Any], read_drawing: Callable[[Any], dict[str, Any]] | None) -> dict[str, Any]:
    """A PDF drawing, read by the drawing_qto block."""
    path = _read_file(data)
    if isinstance(path, str) and path.strip() and not path.strip().lower().endswith(".pdf"):
        raise ModelError(f"process_pdf reads a .pdf drawing, not {path!r}.")
    if read_drawing is None:
        try:
            read_drawing = code_of("drawing_qto", "drawtakeoff").take_off
        except ImportError as exc:
            raise ModelError(f"A PDF drawing is read by the drawing_qto block: {exc}") from exc
    return read_drawing(path)
