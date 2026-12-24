"""Video metadata ingest block — validate and persist camera analytics events."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from pydantic import BaseModel, ValidationError

from app.core.connector_events import ConnectorEvent, VideoMetadata
from app.core.universal_base import UniversalBlock
from app.core.video_store import InMemoryVideoStore, get_video_store

IN_MEMORY = "in memory only: gone when this program ends; set DATA_DIR for a file or DATABASE_URL for a database"


#: What stands beside a record in the call and is no part of it.
_CONTROL = ("action", "metadata", "auto_trigger", "notify_channel", "notify_to", "url", "message", "limit")


def _other_fields(given: Any, model: BaseModel, control: Iterable[str] = (), under: str = "") -> Dict[str, Any]:
    """Every field that was given and that the model has no place for, by its full name."""
    out: Dict[str, Any] = {}
    for name, value in given.items():
        if name not in type(model).model_fields:
            if name not in control and value is not None:
                out[f"{under}{name}"] = value
        elif isinstance(value, list):
            for at, (one, inner) in enumerate(zip(value, getattr(model, name))):
                if isinstance(one, dict) and isinstance(inner, BaseModel):
                    out.update(_other_fields(one, inner, (), f"{under}{name}[{at}]."))
    return out


def _not_given(record: VideoMetadata) -> List[str]:
    """What an anomaly is stored with though the record did not say it."""
    return [f"anomalies[{at}].{name}: {getattr(anomaly, name)!s}" for at, anomaly in enumerate(record.anomalies)
            for name in ("severity", "confidence", "timestamp") if name not in anomaly.model_fields_set]


def _not_a_record(record: VideoMetadata, given: Dict[str, Any]) -> str:
    """Why this is no record of a camera, or nothing. The models check the kinds of the
    fields; what a count, a time or a name can be is checked here."""
    for name in ("source_id", "camera_id"):
        if not getattr(record, name).strip():
            return f"{name} is empty"
    figures = [(f"zones[{at}].{name}", getattr(zone, name)) for at, zone in enumerate(record.zones) for name in ("count", "capacity", "occupancy_pct")]
    figures += [(f"queues[{at}].{name}", getattr(queue, name)) for at, queue in enumerate(record.queues) for name in ("length", "avg_wait_seconds")]
    for name, value in figures:
        if value is not None and not 0 <= value < float("inf"):
            return f"{name} is {value}: it is a number, zero or more"
    if not (record.zones or record.queues or record.anomalies or record.frame_id or record.tags or record.raw_metadata or given.get("timestamp")):
        return "the record holds nothing: no zone, no queue, no anomaly, no frame and no time; nothing was stored"
    return ""


class VideoMetadataIngestBlock(UniversalBlock):
    name = "video_metadata_ingest"
    version = "1.0.0"
    description = (
        "Validate video analytics metadata and persist to the video store: counts and times are zero or more, a record "
        "that holds nothing is refused, a count that was not given stays null, and a field the record has no place for is kept beside it and named in the answer"
    )
    layer = 2
    tags = ["connector", "video", "ingest", "analytics"]
    requires: List[str] = []
    one_call = True

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"camera_id": "lobby-1", "zones": [], "anomalies": []}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "event_id", "type": "text", "label": "Event ID"},
                {"name": "stored", "type": "boolean", "label": "Stored"},
                {"name": "anomaly_count", "type": "number", "label": "Anomalies"},
            ],
        },
        "params": [
            {
                "name": "action",
                "type": "select",
                "label": "Action",
                "options": ["ingest", "list", "health"],
                "default": "ingest",
            },
        ],
        "quick_actions": [
            {"icon": "📹", "label": "Ingest frame", "prompt": "Ingest video metadata"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        action = params.get("action") or data.get("action", "ingest")

        if action == "health":
            store = get_video_store()
            return {
                "status": "healthy",
                "block": self.name,
                "store": type(store).__name__,
            }

        if action == "list":
            camera_id = data.get("camera_id") or params.get("camera_id")
            if not camera_id:
                return {"status": "error", "error": "camera_id required for list"}
            store = get_video_store()
            limit = data.get("limit", params.get("limit", 50))
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                return {"status": "error", "error": "limit must be a whole number from 1"}
            events = await store.list_by_camera(camera_id, limit=limit)
            total = await store.count_by_camera(camera_id)
            return {
                "status": "success",
                "camera_id": camera_id,
                "events": [e.model_dump(mode="json") for e in events],
                "count": len(events),
                "total": total,
                "complete": None if total is None else total == len(events),
                **({"kept": IN_MEMORY} if isinstance(store, InMemoryVideoStore) else {}),
            }

        if action != "ingest":
            return {"status": "error", "error": f"unknown action {str(action)[:40]!r}: ingest, list or health"}
        return await self._ingest(data)

    async def _ingest(self, data: Dict) -> Dict:
        payload = data.get("metadata") or data
        control = _CONTROL if payload is data else ()
        if payload is not data and isinstance(payload, dict):
            # What stands beside the record, the product's camera above all, holds for it too.
            beside = {k: data[k] for k in VideoMetadata.model_fields if data.get(k) is not None}
            for name, value in beside.items():
                if payload.get(name) is not None and payload[name] != value:
                    return {"status": "error", "error": f"{name} is said beside the record and differently in it"}
            payload = {**payload, **beside}
        try:
            metadata = VideoMetadata.model_validate(payload)
        except ValidationError as exc:
            return {"status": "error", "error": "Invalid VideoMetadata", "details": exc.errors()}
        problem = _not_a_record(metadata, payload)
        if problem:
            return {"status": "error", "error": problem}
        # A field this record has no place for is kept beside it, under its own name, and named in the answer.
        others = _other_fields(payload, metadata, control)
        if others:
            metadata.raw_metadata = {**metadata.raw_metadata, "other_fields": others}

        assumed = _not_given(metadata)
        store = get_video_store()
        event_id = await store.store(metadata)

        connector_event = ConnectorEvent(
            source="video_metadata_ingest",
            event_type="video.metadata.ingested",
            payload=metadata.model_dump(mode="json"),
            normalized_data={"event_id": event_id, "camera_id": metadata.camera_id},
            tags=["video", "ingest"],
        )

        result: Dict = {
            "status": "success",
            "event_id": event_id,
            "stored": True,
            **({"kept": IN_MEMORY} if isinstance(store, InMemoryVideoStore) else {}),
            "camera_id": metadata.camera_id,
            "anomaly_count": len(metadata.anomalies),
            **({"other_fields": sorted(others), "note": "kept as they came in raw_metadata.other_fields; not checked"} if others else {}),
            **({"not_given": assumed} if assumed else {}),
            **({"timestamp": "not said in the record; the time it came in was taken"} if payload.get("timestamp") is None else {}),
            "connector_event": connector_event.model_dump(mode="json"),
        }

        if metadata.anomalies and data.get("auto_trigger", True):
            result["trigger_recommended"] = True
            result["anomalies"] = [a.model_dump(mode="json") for a in metadata.anomalies]
            from app.core.reactive_workflow import get_reactive_engine

            workflow_result = await get_reactive_engine().dispatch_video_anomaly(
                metadata.model_dump(mode="json"),
                result["anomalies"],
                notify_channel=data.get("notify_channel"),
                notify_to=data.get("notify_to") or data.get("url"),
                message=data.get("message"),
                auto_trigger=True,
                background=False,
            )
            if workflow_result:
                result["workflow"] = workflow_result

        return result
