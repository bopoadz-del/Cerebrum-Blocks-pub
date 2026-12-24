# Connector Workflows

Reactive video analytics and the platform
reactive workflow engine for Cerebrum Blocks.

## Reactive workflow engine (auto-chaining)

The platform **ReactiveWorkflowEngine** (`app/core/reactive_workflow.py`) matches
connector events to registered triggers and executes block step chains.

### Default built-in trigger

| Event type       | Min severity | Steps                          |
|------------------|--------------|--------------------------------|
| `video.anomaly`  | `medium`     | `notification` (action: send)  |

When `video_metadata_ingest` stores metadata with anomalies and `auto_trigger`
is true (default), the engine dispatches `video.anomaly` and sends a notification.

Environment overrides:

- `VIDEO_ANOMALY_NOTIFY_CHANNEL` — default notification channel (default: `webhook`)
- `VIDEO_ANOMALY_MIN_SEVERITY` — minimum anomaly severity (default: `medium`)

### Register custom triggers

```bash
# List triggers (built-in + custom)
curl http://localhost:8000/v1/workflows/triggers \
  -H "Authorization: Bearer $CEREBRUM_API_KEY"

# Register a custom trigger
curl -X POST http://localhost:8000/v1/workflows/triggers \
  -H "Authorization: Bearer $CEREBRUM_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "event_type": "video.anomaly",
    "min_severity": "high",
    "description": "High anomalies → notification",
    "steps": [
      {
        "block_id": "notification",
        "params": {"action": "send"},
        "input_mapping": {
          "message": "message",
          "channel": "notify_channel",
          "url": "notify_to"
        }
      }
    ]
  }'
```

## REST shortcut (auto-chains via reactive engine)

```bash
curl -X POST http://localhost:8000/v1/video/ingest \
  -H "Authorization: Bearer $CEREBRUM_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "camera_id": "lobby-1",
    "anomalies": [{"anomaly_type": "intrusion", "severity": "critical"}],
    "auto_trigger": true,
    "notify_channel": "webhook",
    "notify_to": "https://hooks.example.com/alerts"
  }'
```

Response includes `workflow` with step results when triggers fire.

Set `"auto_trigger": false` to ingest only (no reactive chain).

## Domain connector kits

| Kit          | Connectors                                      | Key env vars                          |
|--------------|-------------------------------------------------|---------------------------------------|
| law          | `pacer_connector`, `caselaw_connector`          | `PACER_*`, `CASELAW_*`                |
| maintenance  | `cmms_connector`, `iot_sensor_connector`        | `CMMS_*`, `IOT_*`                     |

The Opera connector (`app/blocks/core/opera_connector.py`, `POST /v1/connectors/hotel/opera`)
belongs to no kit.

Install skeleton kits from the Block Store (`POST /store/containers/{kit_id}/install`).

## Storage

Set `DATABASE_URL` to a PostgreSQL/Timescale connection string for durable video event storage. Without it, an in-memory store is used (tests and local dev).
