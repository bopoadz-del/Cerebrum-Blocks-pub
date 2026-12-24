"""Video anomaly trigger — react to anomalies and dispatch notifications or workflow payloads."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.core.connector_events import Anomaly, VideoMetadata
from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock
from app.core.video_store import get_video_store
from app.core.http_errors import error_kind

#: The store is read this far; what lies beyond is said, not passed over.
READ_AT_MOST = 100_000


class VideoAnomalyTriggerBlock(UniversalBlock):
    name = "video_anomaly_trigger"
    version = "1.0.0"
    description = (
        "Looks through video metadata, one event or the video store, for anomalies at or above a severity, and hands them to the notification block. "
        "A recipient (to, url), channel or limit said beside the input is the product's: a request that names another is refused. "
        "The answer says whether the message went out (notified) and how many anomalies are not listed (left_out). "
        "The video store lives in the database that DATABASE_URL names, else in a file under DATA_DIR; without either in the memory of one program."
    )
    layer = 2
    tags = ["connector", "video", "trigger", "anomaly", "reactive"]
    requires: List[str] = ["notification"]

    default_config = {
        "default_channel": "webhook",
        "min_severity": "medium",
        "notify_on_types": [],
    }

    _SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"metadata": {...}, "to": "...", "url": "..."}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "triggered", "type": "boolean", "label": "Triggered"},
                {"name": "anomalies", "type": "json", "label": "Anomalies"},
                {"name": "notification", "type": "json", "label": "Notification Result"},
            ],
        },
        "params": [
            {
                "name": "action",
                "type": "select",
                "label": "Action",
                "options": ["evaluate", "scan_store", "health"],
                "default": "evaluate",
            },
            {
                "name": "channel",
                "type": "select",
                "label": "Notify Channel",
                "options": ["webhook", "email", "slack"],
                "default": "webhook",
            },
            {
                "name": "send_notification",
                "type": "select",
                "label": "Send Notification",
                "options": ["true", "false"],
                "default": "true",
            },
        ],
        "quick_actions": [
            {"icon": "🚨", "label": "Evaluate anomalies", "prompt": "Check metadata for anomalies"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        beside = params or {}
        data = one_call(input_data, beside)
        # Who is told is the product's to say: where it names one, the request adds no other.
        if beside.get("to") is not None or beside.get("url") is not None:
            for name in ("to", "url"):
                if data.get(name) is not None and beside.get(name) is None:
                    return {"status": "error", "error": f"{name} is said only in the input; the product named who is told, and the request does not add another"}
        action = data.get("action", "evaluate")

        if action == "health":
            return {"status": "healthy", "block": self.name, "version": self.version}

        severity = str(data.get("min_severity") or self.config.get("min_severity") or "medium").lower()
        if severity not in self._SEVERITY_RANK:
            return {"status": "error", "error": f"there is no severity {severity!r}; min_severity takes {', '.join(self._SEVERITY_RANK)}"}

        wanted = data.get("notify_on_types") or self.config.get("notify_on_types") or []
        if not isinstance(wanted, (list, tuple)) or not all(isinstance(one, str) and one.strip() for one in wanted):
            return {"status": "error", "error": "notify_on_types is a list of anomaly types"}

        if action == "scan_store":
            return await self._scan_store(data)
        if action != "evaluate":
            return {"status": "error", "error": f"unknown action {str(action)[:60]!r}; it takes evaluate, scan_store or health"}
        return await self._evaluate(data)

    async def _scan_store(self, data: Dict) -> Dict:
        try:
            limit = int(data.get("limit", 50))
            since = datetime.fromisoformat(str(data["since"]).replace("Z", "+00:00")) if data.get("since") else None
        except ValueError as exc:
            return {"status": "error", "error": f"limit must be a whole number and since a date and time: {exc}"}
        if limit < 1:
            return {"status": "error", "error": "limit must be 1 or more"}
        if since is not None and since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        store = get_video_store()
        found = await store.list_anomalies(since=since, limit=READ_AT_MOST)
        qualifying = [a for a in found if self._qualifies(a, data)]
        left_out = max(0, len(qualifying) - limit)
        answer = await self._build_trigger_response(qualifying[:limit], data, left_out=left_out)
        answer.update(looked_at=len(found), qualifying=len(qualifying), left_out=left_out, store=type(store).__name__)
        if len(found) >= READ_AT_MOST:
            answer["note"] = f"only the newest {READ_AT_MOST} anomalies were looked at; name a later since"
        return answer

    async def _evaluate(self, data: Dict) -> Dict:
        metadata_payload = data.get("metadata") or data
        try:
            metadata = VideoMetadata.model_validate(metadata_payload)
        except Exception as exc:
            return {"status": "error", "error": f"Invalid metadata: {exc}"}

        qualifying = [a for a in metadata.anomalies if self._qualifies(a, data)]
        return await self._build_trigger_response(qualifying, data, metadata=metadata)

    def _qualifies(self, anomaly: Anomaly, data: Dict) -> bool:
        min_sev = (
            data.get("min_severity")
            or self.config.get("min_severity")
            or "medium"
        )
        min_rank = self._SEVERITY_RANK.get(str(min_sev).lower(), 1)
        anomaly_rank = self._SEVERITY_RANK.get(
            str(anomaly.severity.value if hasattr(anomaly.severity, "value") else anomaly.severity).lower(),
            0,
        )
        if anomaly_rank < min_rank:
            return False

        allowed_types = data.get("notify_on_types") or self.config.get("notify_on_types") or []
        if allowed_types and anomaly.anomaly_type not in allowed_types:
            return False
        return True

    async def _build_trigger_response(
        self,
        anomalies: List[Anomaly],
        data: Dict,
        metadata: Optional[VideoMetadata] = None,
        left_out: int = 0,
    ) -> Dict:
        if not anomalies:
            return {
                "status": "success",
                "triggered": False,
                "anomalies": [],
                "message": "No qualifying anomalies",
            }

        channel = (
            data.get("channel")
            or self.config.get("default_channel")
            or "webhook"
        )
        message = data.get("message") or self._format_message(anomalies, metadata)
        if left_out:
            message = f"{message} ({left_out} more are not listed here)"
        send = str(data.get("send_notification", "true")).lower() != "false"

        workflow_payload = {
            "trigger": "video_anomaly",
            "anomaly_count": len(anomalies) + left_out,
            "anomalies": [a.model_dump(mode="json") for a in anomalies],
            "camera_id": metadata.camera_id if metadata else data.get("camera_id"),
            "channel": channel,
            "message": message,
        }

        notification_result = None
        if send:
            notification_result = await self._dispatch_notification(channel, message, data, workflow_payload)
        told = bool(notification_result) and notification_result.get("status") == "success" and notification_result.get("sent") is not False

        return {
            "status": "success" if told or not send else "partial",
            "triggered": True,
            "notified": told,
            "anomalies": [a.model_dump(mode="json") for a in anomalies],
            "workflow_payload": workflow_payload,
            "notification": notification_result,
        }

    def _format_message(
        self, anomalies: List[Anomaly], metadata: Optional[VideoMetadata] = None
    ) -> str:
        camera = metadata.camera_id if metadata else "unknown"
        types = ", ".join({a.anomaly_type for a in anomalies})
        return f"Video anomaly alert — camera={camera}, count={len(anomalies)}, types=[{types}]"

    async def _dispatch_notification(
        self, channel: str, message: str, data: Dict, workflow_payload: Dict
    ) -> Optional[Dict]:
        try:
            notif = self.resolve_block("notification")
        except Exception as exc:
            return {"status": "skipped", "reason": f"notification block unavailable: {exc}"}
        if notif is None:
            return {"status": "skipped", "reason": "notification block unavailable"}

        payload = {
            "channel": channel,
            "message": message,
            "to": data.get("to") or data.get("url"),
            "url": data.get("url"),
            "payload": workflow_payload,
        }
        try:
            return await notif.process(payload, {"action": "send"})
        except Exception as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}
