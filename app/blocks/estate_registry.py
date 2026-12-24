"""Estate block: estate_registry.

JSON-file-backed registry for private-estate property/asset records.

- ``create`` (default action; aliases ``register``/``put``): persist a record
  to ``<store_dir>/estate_registry.json``. Duplicate ids are rejected with
  ``status == "error"``.
- ``read`` (alias ``get``): read back the stored record for an id.
- ``list`` (alias ``all``): every stored record, sorted by id.

``store_dir`` is the program's to say, beside the input; a request that names one
is refused. Default: ``$CEREBRUM_ESTATE_REGISTRY_DIR``, else
``$DATA_DIR/estate_registry``, else ``<system temp dir>/cerebrum_estate_registry``,
and then the answer says that this folder does not last. One caller at a time
reads or writes a registry, also across processes, so nothing saved is lost.

The result envelope keeps the consumer contract:
``{"block_id": "estate_registry", "status": "ok"|"error", "result": ...}``
with ``error``/``detail`` added on failure.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from app.core.own_envelope import own_envelope
from app.core.universal_base import UniversalBlock

BLOCK_ID = "estate_registry"
REGISTRY_FILENAME = "estate_registry.json"
ENV_STORE_DIR = "CEREBRUM_ESTATE_REGISTRY_DIR"
WAIT_SECONDS = 30.0
NOT_LASTING = "in the system's temporary folder, which is not kept: set DATA_DIR, or store_dir beside the input"


def _default_store_dir() -> Path:
    env = os.environ.get(ENV_STORE_DIR)
    if env:
        return Path(env)
    if os.environ.get("DATA_DIR"):
        return Path(os.environ["DATA_DIR"]) / BLOCK_ID
    return Path(tempfile.gettempdir()) / "cerebrum_estate_registry"


def _envelope(
    status: str,
    result: Any = None,
    error: str = "",
    detail: Any = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "block_id": BLOCK_ID,
        "status": status,
        "result": result if result is not None else {},
    }
    if status == "error":
        out["error"] = error
        out["detail"] = detail if detail is not None else {}
    return out


def _registry_path(store_dir: Any) -> Path:
    return Path(store_dir).expanduser() / REGISTRY_FILENAME


def _load(store_dir: Any) -> Dict[str, Any]:
    """Load the registry file, returning an empty registry when absent."""
    path = _registry_path(store_dir)
    if not path.is_file():
        return {"schema": "cerebrum.estate_registry.v1", "records": {}}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("records"), dict):
        raise ValueError(f"registry file is corrupt: {path}")
    return raw


def _save(store_dir: Any, data: Dict[str, Any]) -> None:
    """Atomically persist the registry (temp file + os.replace)."""
    path = _registry_path(store_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def _store_dir_of(payload: Dict[str, Any]) -> Path:
    return Path(payload.get("store_dir") or _default_store_dir())


def _record_from(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Build the record from ``record=`` or from the flat input fields. An id said beside the record is the record's: one
    that names itself otherwise is refused."""
    record = payload.get("record")
    if record is not None and not isinstance(record, dict):
        raise ValueError(f"record is an object of fields, not {type(record).__name__}")
    if record is None:
        record = {
            k: v for k, v in payload.items()
            if k not in ("action", "store_dir", "input")
        }
    record = dict(record)
    if payload.get("id"):
        if record.get("id") not in (None, "") and str(record["id"]) != str(payload["id"]):
            raise ValueError(f"the record names itself {str(record['id'])[:60]!r} and is to be stored as {str(payload['id'])[:60]!r}: only one can be its id")
        record["id"] = payload["id"]
    return record


def _create(payload: Dict[str, Any]) -> Dict[str, Any]:
    store_dir = _store_dir_of(payload)
    record = _record_from(payload)
    record_id = record.get("id")
    if record_id is None or str(record_id).strip() == "":
        return _envelope(
            "error", error="record id is required",
            detail={"missing": "id"},
        )
    record["id"] = str(record_id)
    data = _load(store_dir)
    if record["id"] in data["records"]:
        return _envelope(
            "error", error=f"duplicate record id: {record['id']}",
            detail={"id": record["id"], "duplicate": True},
        )
    record.setdefault("registered_at", datetime.now(timezone.utc).isoformat())
    data["records"][record["id"]] = record
    _save(store_dir, data)
    return _envelope(
        "ok", {"record": record, "store_dir": str(store_dir), **_lasts(payload)},
    )


def _read(payload: Dict[str, Any]) -> Dict[str, Any]:
    store_dir = _store_dir_of(payload)
    record_id = str(payload.get("id") or "").strip()
    if not record_id:
        return _envelope(
            "error", error="record id is required",
            detail={"missing": "id"},
        )
    data = _load(store_dir)
    record = data["records"].get(record_id)
    if record is None:
        return _envelope(
            "error", error=f"record not found: {record_id}",
            detail={"id": record_id, "store_dir": str(store_dir)},
        )
    return _envelope("ok", record)


def _list(payload: Dict[str, Any]) -> Dict[str, Any]:
    store_dir = _store_dir_of(payload)
    data = _load(store_dir)
    records = [data["records"][rid] for rid in sorted(data["records"])]
    return _envelope("ok", {"records": records, "count": len(records), **_lasts(payload)})


def _lasts(payload: Dict[str, Any]) -> Dict[str, str]:
    named = payload.get("store_dir") or os.environ.get(ENV_STORE_DIR) or os.environ.get("DATA_DIR")
    return {} if named else {"kept": NOT_LASTING}


def _alone(store_dir: Path) -> sqlite3.Connection:
    """The right to use this registry, until the connection is closed; the system gives it back when a program ends."""
    store_dir.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(str(store_dir / "estate_registry.lock"), timeout=WAIT_SECONDS, isolation_level=None)
    try:
        lock.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as busy:
        lock.close()
        raise TimeoutError(f"the registry is in use, nothing was saved: try again ({busy})") from busy
    return lock


class EstateRegistryBlock(UniversalBlock):
    """JSON-file-backed registry of private-estate property/asset records."""

    name = "estate_registry"
    version = "1.0.0"
    description = (
        "JSON-file-backed registry of property and asset records: create with "
        "duplicate-id rejection and read-back of stored records."
    )
    layer = 3
    tags = ["estate", "private_estate_operations", "steward"]
    requires = []

    default_config = {}

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"action": "create", "id": "est-1", "data": {"name": "Manor"}}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "status", "type": "string", "label": "Status"},
                {"name": "result", "type": "json", "label": "Result"},
                {"name": "error", "type": "string", "label": "Error"},
                {"name": "detail", "type": "json", "label": "Detail"},
            ],
        },
        "quick_actions": [
            {"icon": "📝", "label": "Create Record", "prompt": '{"action": "create", "id": "", "data": {}}'},
            {"icon": "🔎", "label": "Read Record", "prompt": '{"action": "read", "id": ""}'},
            {"icon": "📋", "label": "List Records", "prompt": '{"action": "list"}'},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Execute the estate_registry block."""
        params = params or {}
        payload = input_data if input_data is not None else {k: v for k, v in params.items() if k != "input"}
        if not isinstance(payload, dict):
            # A bare value (number, string, list) is not a record. Refuse it
            # rather than coercing it into a record keyed on its string form.
            return _envelope(
                "error",
                error=f"input must be an object with a record (got {type(payload).__name__})",
                detail={"type": type(payload).__name__},
            )
        # What the program says beside the input holds; the shared base has
        # refused a call whose input says one of these differently.
        beside = {k: params[k] for k in ("action", "id", "record", "data", "store_dir") if params.get(k) is not None}
        if payload.get("store_dir") and "store_dir" not in beside:
            return _envelope("error", error="store_dir is the program's to say, beside the input, not the request's", detail={"field": "store_dir"})
        payload = {**payload, **beside}
        action = str(payload.get("action", "create")).lower()
        try:
            with closing(_alone(_store_dir_of(payload).expanduser())):
                return self._act(action, payload)
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    @staticmethod
    def _act(action: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if action in ("create", "register", "put"):
            return _create(payload)
        if action in ("read", "get"):
            return _read(payload)
        if action in ("list", "all"):
            return _list(payload)
        return _envelope(
            "error", error=f"unknown action: {action}",
            detail={"action": action, "known": ["create", "read", "list"]},
        )

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        """Return the standardized ``ok``/``error`` envelope unchanged.

        The estate blocks commit to the consumer contract directly
        (``{"block_id", "status": "ok"|"error", "result", "error", "detail"}``),
        so the base-class ``success``/``error`` remapping must not apply.
        """
        return own_envelope(await super().execute(input_data, params), BLOCK_ID)
