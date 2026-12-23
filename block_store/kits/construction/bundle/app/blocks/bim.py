"""BIM Block - reads IFC models: what they hold, what stands in a box, and what changed between two versions.

The reading itself is the bim_extractor block's. A DWG is not read; a drawing in PDF goes to the drawing_qto block.
"""

import os
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List

from app.blocks.bim_extractor import BIMExtractorBlock, ModelError, boxes, global_id, number, of_types, opened_model, refusal
from app.core.universal_base import UniversalBlock

DWG_NOT_SUPPORTED = "DWG is not supported. Export an IFC model from your CAD software, or DXF or PDF for a drawing."
#: How many rows of one kind an answer holds; its counts are always over all of them.
MOST_ROWS = 500


def _read_file(data: Dict[str, Any]) -> Any:
    path = data.get("file_path")
    if isinstance(path, str) and path.strip().lower().endswith(".dwg"):
        raise ModelError(DWG_NOT_SUPPORTED, format="dwg", client_error_status=415)
    return path


def _say(element: Any) -> Dict[str, Any]:
    return {"id": global_id(element), "ifc_type": element.is_a(), "name": getattr(element, "Name", None) or ""}


class BIMBlock(UniversalBlock):
    """IFC models: parse, list elements, find what stands in a box, compare two versions, index a folder."""

    auto_validate = False
    name = "bim"
    version = "1.2.0"
    description = ("Read IFC models: their elements by type, the elements in a box, the elements added and removed between two versions, and "
                   "the models of a folder")
    requires = ["bim_extractor", "drawing_qto"]
    layer = 6  # Domain layer
    tags = ["construction", "bim", "cad", "domain"]
    default_config = {}

    ACTIONS = ("index_folder", "parse_ifc", "extract_dwg_metadata", "process_pdf", "get_elements", "spatial_query", "compare_versions")

    ui_schema = {
        "input": {"type": "file", "accept": [".ifc", ".pdf"], "placeholder": "IFC path or folder payload", "multiline": False},
        "output": {"type": "json", "fields": [{"name": "result", "type": "json", "label": "Result"}]},
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS), "default": "parse_ifc"}],
        "quick_actions": [],
    }

    #: What a folder may hold for a BIM manager, by extension.
    SUPPORTED_FORMATS = {".ifc": "bim_model", ".dxf": "cad_exchange", ".pdf": "drawing_pdf", ".rvt": "revit_model", ".nwd": "navisworks",
                         ".xlsx": "schedule", ".csv": "data_export"}

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if isinstance(input_data, str):
            data: Dict[str, Any] = {**params, "file_path": input_data}
        elif isinstance(input_data, dict) or input_data is None:
            data = {**params, **(input_data or {})}
        else:
            return {"status": "error", "error": f"The input must be a model's path or an object with file_path, not {input_data!r}."}
        if data.get("file_path") is None:
            data["file_path"] = next((data[k] for k in ("path", "text", "input") if data.get(k) is not None), None)
        action = params.get("action") or data.get("action")
        do = {"index_folder": self._index_folder, "parse_ifc": self._parse, "extract_dwg_metadata": self._dwg, "process_pdf": self._pdf,
              "get_elements": self._get_elements, "spatial_query": self._spatial_query, "compare_versions": self._compare}
        if not isinstance(action, str) or action not in do:
            return {"status": "error", "error": f"Unknown action: {action!r}. Valid actions: {', '.join(self.ACTIONS)}.", "valid_actions": list(self.ACTIONS)}
        try:
            return await do[action](data)
        except ModelError as exc:
            return refusal(exc)

    # ---------- one model ----------
    async def _parse(self, data: Dict[str, Any], most_rows: int = MOST_ROWS) -> Dict[str, Any]:
        """A model's elements with their properties; ``element_types`` keeps some types and their subtypes."""
        types = data.get("element_types")
        if types is not None and not types:
            raise ModelError("element_types is an empty list. Name IFC types such as IfcWall, or leave it out for all of them.")
        extractor = self.resolve_block("bim_extractor") or BIMExtractorBlock()
        read = await extractor.process(
            {"file_path": _read_file(data)}, {"run_clash_detection": False, "max_rows": most_rows, "max_elements": 1_000_000, **({"element_types": types} if types is not None else {})})
        if read.get("status") != "success":
            return read
        return {
            "status": "success", "file": data["file_path"], "schema": read["ifc_schema"], "units": read["units"], "project": read["project_info"],
            "count": read["element_count"], "count_by_category": {c: q["count"] for c, q in read["quantities"].items()},
            "elements": read["building_elements"], "elements_cut_short": read["building_elements_truncated"], "other_elements": read["other_elements"],
            "element_types_filter": sorted(types) if types is not None else None,
        }

    async def _get_elements(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """The elements of one type, and of those only the ones whose properties have the values asked for."""
        kind = data.get("element_type")
        if not isinstance(kind, str) or not kind.strip():
            raise ModelError("element_type must be an IFC type such as IfcWall.")
        wanted = data.get("properties") or {}
        if not isinstance(wanted, dict):
            raise ModelError('properties must name the values looked for: {"<property set>.<property>": <value>}.')
        read = await self._parse({**data, "element_types": [kind]}, most_rows=1_000_000 if wanted else MOST_ROWS)
        if read.get("status") == "success" and wanted:
            matching = [e for e in read["elements"] if all(e.get("properties", {}).get(k, e.get(k)) == v for k, v in wanted.items())]
            read.update(elements=matching[:MOST_ROWS], elements_cut_short=len(matching) > MOST_ROWS, count_with_properties=len(matching))
        return read

    async def _spatial_query(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """The elements whose own box meets the box asked for, both in metres of the model's world."""
        box = data.get("bbox") if data.get("bbox") is not None else data.get("bounding_box")
        if not isinstance(box, (list, tuple)) or len(box) != 6:
            raise ModelError("bbox must be six numbers [xmin, ymin, zmin, xmax, ymax, zmax] in metres.")
        box = [number(v, "each number of bbox", least=float("-inf")) for v in box]
        if any(box[i] > box[i + 3] for i in range(3)):
            raise ModelError("bbox has a minimum that is more than its maximum.")
        seconds = number(data.get("timeout_s", 60.0), "timeout_s", least=0.001)
        with opened_model(_read_file(data)) as model:
            asked = of_types(model, data["element_types"] if data.get("element_types") is not None else ["IfcElement"])
            asked = [e for e in asked if not e.is_a("IfcFeatureElement")]
            stood, shapeless, timed_out = boxes(model, asked, seconds)
            if timed_out:
                raise ModelError(f"The model is too large to look through in {seconds:g} seconds: name element_types, or give a higher timeout_s.")
            hits = [e for e, b in stood if all(b[i] <= box[i + 3] and b[i + 3] >= box[i] for i in range(3))]
            by_type: Dict[str, Dict[str, Any]] = {}
            for element in hits:
                entry = by_type.setdefault(element.is_a(), {"count": 0, "ids": []})
                entry["count"] += 1
                if entry["count"] <= MOST_ROWS:
                    entry["ids"].append(global_id(element))
            return {"status": "success", "bbox": box, "unit": "metre", "elements_considered": len(asked), "elements_without_geometry": shapeless,
                    "match_count": len(hits), "matches_by_type": by_type}

    # ---------- two versions ----------
    async def _compare(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Every element of two versions, by its own id: how many of each type, which were added, which were taken away."""
        sides = {}
        for side in ("old_version", "new_version"):
            path = data.get(side)
            if path is None or (isinstance(path, str) and not path.strip()):
                raise ModelError("Both old_version and new_version are needed: the paths of two IFC models.")
            try:
                with opened_model(_read_file({"file_path": path})) as model:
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
            "rows_cut_short": max(len(added), len(removed), len(changed)) > MOST_ROWS, "notes": notes,
        }

    # ---------- a folder ----------
    async def _index_folder(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """The BIM files of a folder, and what each IFC model holds. Nothing is kept: the answer is the index."""
        folder = data.get("folder_path")
        if not isinstance(folder, str) or not folder.strip() or "\0" in folder or not os.path.isdir(folder):
            raise ModelError(f"folder_path must be the path of a folder, not {folder!r}.")
        files: List[Dict[str, Any]] = []
        not_supported: List[Dict[str, str]] = []
        for entry in sorted(os.scandir(folder), key=lambda e: e.name):
            ext = os.path.splitext(entry.name)[1].lower()
            if not entry.is_file():
                continue
            if ext == ".dwg":
                not_supported.append({"name": entry.name, "error": DWG_NOT_SUPPORTED})
            if ext not in self.SUPPORTED_FORMATS:
                continue
            stat = entry.stat()
            info = {"name": entry.name, "path": entry.path, "type": self.SUPPORTED_FORMATS[ext], "size": stat.st_size,
                    "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()}
            if ext == ".ifc":
                info.update(self._heading(entry.path))
            files.append(info)
        if not files and not not_supported:
            raise ModelError(f"The folder holds no file of a kind this block knows ({', '.join(self.SUPPORTED_FORMATS)}).")
        return {"status": "success", "project_id": data.get("project_id"), "folder": folder, "indexed": len(files), "files": files,
                "by_type": dict(Counter(f["type"] for f in files)), "not_read": [f["name"] for f in files if f.get("error")],
                "not_supported": not_supported}

    @staticmethod
    def _heading(path: str) -> Dict[str, Any]:
        """What a model says of itself, or why it could not be read."""
        try:
            with opened_model(path) as model:
                first = {kind: next(iter(model.by_type(kind)), None) for kind in ("IfcProject", "IfcSite", "IfcBuilding")}
                counts = Counter(e.is_a() for e in model.by_type("IfcElement") if not e.is_a("IfcFeatureElement"))
                return {"schema": model.schema, "project_name": getattr(first["IfcProject"], "Name", None), "site_name": getattr(first["IfcSite"], "Name", None),
                        "building_name": getattr(first["IfcBuilding"], "Name", None), "element_counts": dict(sorted(counts.items())),
                        "total_elements": sum(counts.values())}
        except ModelError as exc:
            return {"error": str(exc)}

    # ---------- what other formats get ----------
    async def _dwg(self, data: Dict[str, Any]) -> Dict[str, Any]:
        raise ModelError(DWG_NOT_SUPPORTED, format="dwg", client_error_status=415)

    async def _pdf(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """A PDF drawing, read by the drawing_qto block."""
        path = _read_file(data)
        if isinstance(path, str) and path.strip() and not path.strip().lower().endswith(".pdf"):
            raise ModelError(f"process_pdf reads a .pdf drawing, not {path!r}.")
        reader = self.resolve_block("drawing_qto")
        if reader is None:
            raise ModelError("A PDF drawing is read by the drawing_qto block, which is not switched on here.")
        return await reader.process({"file_path": path}, {"action": "read"})
