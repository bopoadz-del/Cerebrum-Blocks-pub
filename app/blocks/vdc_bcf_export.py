"""VDC BCF export: clashes as a BCF 2.1 file that a coordination program opens.

One folder for each clash with its markup and a camera that looks at the place of the clash. A clash without a place is
refused, for a camera must look at something real. A snapshot is written only when the caller gives a PNG.
"""
from __future__ import annotations

import math
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from xml.etree import ElementTree as ET

from app.core.universal_base import UniversalBlock

_IFC_GUID = re.compile(r"[0-3][0-9A-Za-z_$]{21}")
_PNG = b"\x89PNG\r\n\x1a\n"


def camera(center):
    """Where the camera stands (5, 5 and 3 m off the clash), the way it looks, and up."""
    pos = {"x": center[0] + 5.0, "y": center[1] + 5.0, "z": center[2] + 3.0}
    direction = {
        "x": center[0] - pos["x"],
        "y": center[1] - pos["y"],
        "z": center[2] - pos["z"],
    }
    length = math.sqrt(sum(v * v for v in direction.values()))
    if length > 0:
        direction = {k: v / length for k, v in direction.items()}
    return pos, direction, {"x": 0.0, "y": 0.0, "z": 1.0}


def _xml(root: ET.Element) -> bytes:
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True)


def topic_guid(ident: str) -> str:
    """A BCF topic is named by a GUID: the clash's own id when it is one, else always the same GUID for the same id."""
    try:
        return str(uuid.UUID(ident))
    except ValueError:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, "vdc-clash:" + ident))


def markup_xml(topic) -> bytes:
    root = ET.Element("Markup")
    topic_el = ET.SubElement(root, "Topic", Guid=topic["guid"], TopicType="Clash", TopicStatus="Open")
    ET.SubElement(topic_el, "Title").text = topic["title"]
    ET.SubElement(topic_el, "Priority").text = topic["priority"]
    ET.SubElement(topic_el, "CreationDate").text = topic["created"]
    ET.SubElement(topic_el, "CreationAuthor").text = topic["author"]
    ET.SubElement(topic_el, "Description").text = topic["description"]
    view = ET.SubElement(root, "Viewpoints", Guid=topic["view_guid"])
    ET.SubElement(view, "Viewpoint").text = "viewpoint.bcfv"
    if topic["snapshot_png"]:
        ET.SubElement(view, "Snapshot").text = "snapshot.png"
    return _xml(root)


def viewpoint_xml(topic) -> bytes:
    root = ET.Element("VisualizationInfo", Guid=topic["view_guid"])
    known = [str(e) for e in topic["elements"] if _IFC_GUID.fullmatch(str(e))]
    if known:  # a program can mark an element only by its IFC id
        selection = ET.SubElement(ET.SubElement(root, "Components"), "Selection")
        for ident in known:
            ET.SubElement(selection, "Component", IfcGuid=ident)
    cam = ET.SubElement(root, "PerspectiveCamera")
    for name, value in zip(("CameraViewPoint", "CameraDirection", "CameraUpVector"), camera(topic["center"])):
        at = ET.SubElement(cam, name)
        for axis in ("x", "y", "z"):
            ET.SubElement(at, axis.upper()).text = repr(value[axis])
    ET.SubElement(cam, "FieldOfView").text = "60"
    return _xml(root)


def _error(message: str) -> Dict[str, Any]:
    return {"status": "error", "error": message}


class VdcBcfExportBlock(UniversalBlock):
    """Write a BCF 2.1 zip from clash dicts."""

    name = "vdc_bcf_export"
    version = "1.1.0"
    classification = "verified_executable"
    requires = []
    layer = 2
    tags = ["vdc", "bim", "bcf"]
    default_config = {}
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [{"name": "action", "type": "select", "options": ["export"], "default": "export"}],
        "quick_actions": [],
    }

    async def process(self, input_data, params=None):
        data, refused = self.input_object(input_data, 'give {"clashes": [...], "output_path": "issues.bcfzip"}')
        if refused:
            return _error(refused)
        action = (params or {}).get("action") or data.get("action") or "export"
        if action != "export":
            return _error(f"Unknown action: {action!r}. The only one is export.")
        return self.export(data.get("clashes"), data.get("output_path"), author=data.get("author") or "store")

    def export(self, clashes, output_path, author="store"):
        if not isinstance(output_path, (str, Path)) or not str(output_path).strip() or "\0" in str(output_path):
            return _error("output_path required: the path of the file to write.")
        out = Path(output_path)
        if out.is_dir():
            return _error("output_path is a folder; give the path of the file to write.")
        if clashes is None:
            return _error("clashes is missing: give the clashes to write.")
        if not isinstance(clashes, (list, tuple)):
            return _error(f"clashes must be a list, not {clashes!r}.")
        if not clashes:
            return _error("clashes is an empty list: there is nothing to write.")
        if not isinstance(author, str) or not author.strip():
            return _error("author must be a name.")
        topics: List[Dict[str, Any]] = []
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for place, clash in enumerate(clashes, 1):
            fault, topic = self._topic(clash)
            if fault:
                return _error(f"Clash number {place} {fault}. Nothing was written.")
            if topic["guid"] in {t["guid"] for t in topics}:
                return _error(f"Clash number {place} has the id of another clash. Nothing was written.")
            topics.append({**topic, "created": created, "author": author.strip()})
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            self._write(out, topics)
        except OSError as exc:
            return _error(f"The file could not be written: {exc}")
        return {
            "status": "ok",
            "output_path": str(out),
            "topics": len(topics),
            "topic_guids": {t["id"]: t["guid"] for t in topics},
            "author": author.strip(),
            "snapshot_written": any(t["snapshot_png"] for t in topics),
        }

    @staticmethod
    def _topic(clash: Any):
        """``(why it cannot be written, its topic)``."""
        if not isinstance(clash, dict):
            return f"is not an object ({clash!r})", None
        elements = [clash.get("element_a"), clash.get("element_b")]
        whole = all(e not in (None, "") for e in elements)
        ident = clash.get("id") or ("|".join(map(str, elements)) if whole else None)
        if ident is None:
            return "has neither an id nor its two elements", None
        if not clash.get("title") and not whole:
            return "has neither a title nor its two elements", None
        center = clash.get("intersection_center")
        if not isinstance(center, (list, tuple)) or len(center) != 3 or any(
                isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c) for c in center):
            return "needs intersection_center, three numbers in metres", None
        snapshot = clash.get("snapshot_png")
        if snapshot is not None and not (isinstance(snapshot, (bytes, bytearray)) and bytes(snapshot[:8]) == _PNG):
            return "has a snapshot_png that is not a PNG picture", None
        facts = [f"{name}={clash[key]}" for name, key in (("volume", "intersection_volume"), ("penetration", "penetration_depth"), ("distance", "distance"))
                 if clash.get(key) is not None]
        guid = topic_guid(str(ident))
        return None, {
            "id": str(ident), "guid": guid, "view_guid": str(uuid.uuid5(uuid.UUID(guid), "viewpoint")), "elements": elements,
            "title": str(clash.get("title") or f"{elements[0]} vs {elements[1]}"),
            "description": str(clash.get("description") or " ".join(facts) or "No figures were given for this clash."),
            "priority": str(clash.get("severity") or "normal"), "center": [float(c) for c in center],
            "snapshot_png": bytes(snapshot) if snapshot else None,
        }

    @staticmethod
    def _write(out: Path, topics: List[Dict[str, Any]]) -> None:
        version = ET.Element("Version", VersionId="2.1")
        ET.SubElement(version, "DetailedVersion").text = "2.1"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("bcf.version", _xml(version))
            for topic in topics:
                zf.writestr(f"{topic['guid']}/markup.bcf", markup_xml(topic))
                zf.writestr(f"{topic['guid']}/viewpoint.bcfv", viewpoint_xml(topic))
                if topic["snapshot_png"]:
                    zf.writestr(f"{topic['guid']}/snapshot.png", topic["snapshot_png"])
