"""Workflow scheduler — durable per-record triggers, fired by code.

An INDEPENDENT, self-contained Store block. It imports no other block; its
durable schedule store, idempotency-key dedup, bounded-retry policy, the
``spans[]`` / ``no_span`` convention, and the per-execution trace event are all
defined here.

WHAT IT DOES
------------
``schedule``  Store a durable schedule: a ``trigger_at`` time, a ``payload_ref``
    (a reference to the work, never the payload itself), and an
    ``idempotency_key``. Scheduling the same key twice is suppressed — the first
    schedule stands and the duplicate is reported, not stored again.

``due``       List schedules whose ``trigger_at`` is at or before a given
    ``now`` and which have not yet fired. A ``now`` that is no time is refused.

``fire``      Fire a due schedule by running a wired executor. **No model is in
    the execution path** — the executor is plain code. Firing is idempotent: a
    schedule fires once; firing it again is suppressed by its idempotency key and
    the executor is not called twice. The notify/execute step may be retried a
    bounded number of times; the durable state write that marks the schedule
    fired happens once and is never retried. Exactly one trace event per
    execution.

    A schedule is claimed before its work runs, so two workers never run it
    twice. If the program stops in the middle, the schedule stays ``firing``: it
    may or may not have been done, so a person looks and then fires it again with
    ``run_again: true``, or cancels it.

``cancel``    Mark a scheduled trigger cancelled so it will not fire.

The block has no clock of its own: nothing fires until the product asks for
``due`` and calls ``fire``.

``health``    Report store size and wiring without firing anything.

WHERE IT IS KEPT
----------------
Give the block ``config={"store_path": "<file>"}``: the schedules live in that
SQLite file and survive a restart. Without it they live in memory, are lost when
the program stops, and every answer about them says ``"durable": false``.

FAIL CLOSED
-----------
An unknown action, a malformed schedule, a fire with no executor wired, or a
fire of a schedule that is not due are explicit refusals — never a quiet
success and never a fabricated execution.
"""

from __future__ import annotations

import inspect
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.core.block_result import BlockResult
from app.core.one_call import NotOneCall
from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)

_ACTIONS = ("schedule", "due", "fire", "cancel", "health")

# States a schedule moves through. Writes between them happen once each.
_SCHEDULED = "scheduled"
_FIRING = "firing"
_FIRED = "fired"
_CANCELLED = "cancelled"
_FAILED = "failed"


# --------------------------------------------------------------------------
# spans[] / no_span (vendored)
# --------------------------------------------------------------------------


@dataclass
class Span:
    kind: str
    locator: str
    detail: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"kind": self.kind, "locator": self.locator}
        if self.detail is not None:
            out["detail"] = self.detail
        return out


def spans_payload(spans: List[Span]) -> Dict[str, Any]:
    if spans:
        return {"spans": [s.to_dict() for s in spans]}
    return {"spans": [], "no_span": "no schedule was touched"}


def _schedule_locator(schedule_id: str) -> str:
    return "schedule:" + schedule_id


# --------------------------------------------------------------------------
# Trace event (vendored) — one per execution
# --------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TraceEvent:
    call: str
    arguments: Dict[str, Any]
    result: str
    started_at: str
    duration_ms: int
    attempts: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        event: Dict[str, Any] = {
            "call": self.call,
            "arguments": dict(self.arguments),
            "result": self.result,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
        }
        if self.attempts is not None:
            event["attempts"] = self.attempts
        return event


# --------------------------------------------------------------------------
# Durable schedule record (vendored)
# --------------------------------------------------------------------------


@dataclass
class Schedule:
    schedule_id: str
    trigger_at: str
    payload_ref: str
    idempotency_key: str
    state: str = _SCHEDULED
    attempts: int = 0
    created_at: str = field(default_factory=_utc_now_iso)
    fired_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schedule_id": self.schedule_id,
            "trigger_at": self.trigger_at,
            "payload_ref": self.payload_ref,
            "idempotency_key": self.idempotency_key,
            "state": self.state,
            "attempts": self.attempts,
            "created_at": self.created_at,
            "fired_at": self.fired_at,
        }


def _parse_iso(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        # A malformed timestamp is a validation failure the caller sees as a
        # refusal; it is logged rather than swallowed silently.
        logger.debug("could not parse ISO datetime %r", value)
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


#: An executor runs the referenced work. It is plain code — NO model is invoked
#: in this path. It receives the payload_ref and returns any JSON-able result.
Executor = Callable[[str], Any]


# --------------------------------------------------------------------------
# The block
# --------------------------------------------------------------------------


class WorkflowSchedulerBlock(UniversalBlock):
    """Durable per-record scheduler: store, list due, fire-once by code."""

    name = "workflow_scheduler"
    version = "1.0.0"
    description = (
        "Durable per-record scheduler, fired when the product calls it. Stores trigger time, payload reference "
        "and idempotency key; code fires the trigger with no model in the path; "
        "bounded retries on notify only; duplicate suppression by idempotency "
        "key; one trace event per execution."
    )
    layer = 2
    tags = ["scheduler", "jobs", "workflow"]
    requires: List[str] = []
    one_call = True

    default_config: Dict[str, Any] = {
        # Bounded retries for the notify/execute step only. The durable state
        # write is never retried.
        "max_notify_retries": 2,
        # The SQLite file the schedules are kept in. None: in memory only.
        "store_path": None,
    }

    ui_schema: Dict[str, Any] = {
        "input": {"type": "json", "placeholder": "{'action': 'schedule', ...}"},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        path = self.config.get("store_path")
        self._durable = bool(path)
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path) if path else ":memory:", timeout=30, check_same_thread=False, isolation_level=None)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS workflow_schedules (number INTEGER PRIMARY KEY AUTOINCREMENT, "
            "trigger_at TEXT NOT NULL, payload_ref TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, "
            "state TEXT NOT NULL, attempts INTEGER NOT NULL, created_at TEXT NOT NULL, fired_at TEXT)"
        )
        self._executor: Optional[Executor] = None
        self._trace_log: List[TraceEvent] = []

    # -- wiring -------------------------------------------------------------

    def wire_executor(self, executor: Executor) -> None:
        self._executor = executor

    def trace_events(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self._trace_log]

    def schedules(self) -> List[Dict[str, Any]]:
        return [s.to_dict() for s in self._read()]

    def close(self) -> None:
        self._db.close()

    # -- the store ----------------------------------------------------------

    def _read(self, where: str = "1=1", *values: Any) -> List[Schedule]:
        with self._lock:
            rows = self._db.execute(
                "SELECT number, trigger_at, payload_ref, idempotency_key, state, attempts, created_at, fired_at "
                "FROM workflow_schedules WHERE " + where + " ORDER BY number", values,
            ).fetchall()
        return [Schedule("sch-%d" % row[0], *row[1:]) for row in rows]

    def _move(self, record: Schedule, state: str, *from_states: str, fired_at: Optional[str] = None) -> bool:
        """Move a schedule on, only if it still is where the caller saw it."""
        marks = ",".join("?" for _ in from_states)
        with self._lock:
            moved = self._db.execute(
                "UPDATE workflow_schedules SET state=?, attempts=?, fired_at=? WHERE idempotency_key=? AND state IN (" + marks + ")",
                (state, record.attempts, fired_at, record.idempotency_key, *from_states),
            ).rowcount
        if moved:
            record.state, record.fired_at = state, fired_at
        return bool(moved)

    # -- dispatch -----------------------------------------------------------

    def _one_call(self, input_data: Any, params: Dict[str, Any]) -> Any:
        """What time it is decides whether the work runs, so for ``fire`` it is the program's word alone."""
        if isinstance(input_data, dict) and input_data.get("now") is not None and (params or {}).get("now") is None:
            action = (params or {}).get("action") or input_data.get("action")
            if str(action or "").strip() == "fire":
                raise NotOneCall("now is in the input: what time it is is the program's to say, beside the input; left out, the clock is read")
        return super()._one_call(input_data, params)

    async def process(self, input_data: Any, params: Dict[str, Any] = None) -> Dict:
        params = params or {}
        payload = input_data if isinstance(input_data, dict) else {}
        action = str(params.get("action") or payload.get("action") or "").strip()

        if action not in _ACTIONS:
            return BlockResult.failed(
                "unknown action %r (supported: %s)" % (action, ", ".join(_ACTIONS)),
                data=spans_payload([]),
            ).to_dict()

        if action == "schedule":
            return self._schedule(payload)
        if action == "due":
            return self._due(payload)
        if action == "fire":
            return await self._fire(payload)
        if action == "cancel":
            return self._cancel(payload)
        return self._health()

    # -- schedule -----------------------------------------------------------

    def _schedule(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        trigger_at = payload.get("trigger_at")
        payload_ref = payload.get("payload_ref")
        idem = payload.get("idempotency_key")

        if _parse_iso(trigger_at) is None:
            return self._fail("schedule", "trigger_at must be an ISO-8601 time", started_at, started)
        if not isinstance(payload_ref, str) or not payload_ref.strip():
            return self._fail(
                "schedule",
                "payload_ref must be a non-empty reference string (not the payload itself)",
                started_at, started,
            )
        if not isinstance(idem, str) or not idem.strip():
            return self._fail("schedule", "idempotency_key must be a non-empty string", started_at, started)
        idem = idem.strip()

        # One write. Duplicate suppression: the first schedule for a key stands.
        with self._lock:
            stored = self._db.execute(
                "INSERT INTO workflow_schedules (trigger_at, payload_ref, idempotency_key, state, attempts, created_at) "
                "VALUES (?,?,?,?,0,?) ON CONFLICT(idempotency_key) DO NOTHING",
                (_parse_iso(trigger_at).isoformat(), payload_ref.strip(), idem, _SCHEDULED, _utc_now_iso()),
            ).rowcount
        record = existing = self._read("idempotency_key=?", idem)[0]
        if not stored:
            self._emit_trace("schedule", {"idempotency_key": idem}, "suppressed_duplicate", started_at, started)
            return BlockResult.ok(
                data={
                    "suppressed": True,
                    "durable": self._durable,
                    "schedule": existing.to_dict(),
                    **spans_payload([Span("schedule", _schedule_locator(existing.schedule_id), "existing")]),
                },
            ).to_dict()

        schedule_id = record.schedule_id
        self._emit_trace("schedule", {"schedule_id": schedule_id}, "ok", started_at, started)
        return BlockResult.ok(
            data={
                "suppressed": False,
                "durable": self._durable,
                "schedule": record.to_dict(),
                **spans_payload([Span("schedule", _schedule_locator(schedule_id), "created")]),
            },
        ).to_dict()

    # -- due ----------------------------------------------------------------

    def _due(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        now = self._now(payload)
        if now is None:
            return self._fail("due", "now must be an ISO-8601 time, or be left out", started_at, started)
        due = [s for s in self._read("state=?", _SCHEDULED) if _parse_iso(s.trigger_at) <= now]
        spans = [Span("schedule", _schedule_locator(s.schedule_id), "due") for s in due]
        self._emit_trace("due", {"count": len(due)}, "ok", started_at, started)
        return BlockResult.ok(
            data={"due": [s.to_dict() for s in due], "durable": self._durable, **spans_payload(spans)},
        ).to_dict()

    # -- fire (one execution) ----------------------------------------------

    async def _fire(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        record = self._locate(payload)
        if record is None:
            return self._fail("fire", "no schedule matches the given schedule_id/idempotency_key", started_at, started)

        # Idempotent: a fired schedule does not fire again. Duplicate suppressed.
        if record.state == _FIRED:
            self._emit_trace(
                "fire", {"schedule_id": record.schedule_id}, "suppressed_duplicate",
                started_at, started, attempts=record.attempts,
            )
            return BlockResult.ok(
                data={
                    "suppressed": True,
                    "schedule": record.to_dict(),
                    **spans_payload([Span("schedule", _schedule_locator(record.schedule_id), "already_fired")]),
                },
            ).to_dict()
        if record.state == _CANCELLED:
            return self._refuse("fire", "schedule is cancelled", record, started_at, started)

        if record.state == _FIRING and payload.get("run_again") is not True:
            return self._refuse(
                "fire", "it is running now, or the program stopped while it ran: see whether the work was done, "
                "then fire it with run_again true or cancel it", record, started_at, started)

        now = self._now(payload)
        if now is None:
            return self._fail("fire", "now must be an ISO-8601 time, or be left out", started_at, started)
        if _parse_iso(record.trigger_at) > now:
            return self._refuse("fire", "schedule is not due yet", record, started_at, started)

        if self._executor is None:
            return self._fail(
                "fire", "no executor is wired; refusing to report a trigger that did not run",
                started_at, started,
            )

        # Claimed before the work runs: of two workers, one gets it.
        if not self._move(record, _FIRING, record.state):
            return self._refuse("fire", "another worker took it first", record, started_at, started)

        # Bounded retries on the notify/execute step ONLY.
        max_retries = int(self.config.get("max_notify_retries") or 0)
        last_error: Optional[str] = None
        result_value: Any = None
        succeeded = False
        for attempt in range(1, max_retries + 2):  # 1 try + max_retries
            record.attempts = attempt
            try:
                result_value = self._executor(record.payload_ref)
                if inspect.isawaitable(result_value):  # an async worker has done nothing until it is awaited
                    result_value = await result_value
                succeeded = True
                break
            except Exception as exc:
                last_error = str(exc)

        # The durable state write happens ONCE here, not inside the retry loop.
        if succeeded:
            self._move(record, _FIRED, _FIRING, fired_at=_utc_now_iso())
            self._emit_trace(
                "fire", {"schedule_id": record.schedule_id}, "ok",
                started_at, started, attempts=record.attempts,
            )
            return BlockResult.ok(
                data={
                    "suppressed": False,
                    "schedule": record.to_dict(),
                    "result": result_value,
                    **spans_payload([Span("schedule", _schedule_locator(record.schedule_id), "fired")]),
                },
            ).to_dict()

        self._move(record, _FAILED, _FIRING)
        self._emit_trace(
            "fire", {"schedule_id": record.schedule_id}, "failed",
            started_at, started, attempts=record.attempts,
        )
        return BlockResult.failed(
            "executor failed after %d attempt(s): %s" % (record.attempts, last_error),
            data={"schedule": record.to_dict(), **spans_payload([])},
        ).to_dict()

    # -- cancel -------------------------------------------------------------

    def _cancel(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        record = self._locate(payload)
        if record is None:
            return self._fail("cancel", "no schedule matches the given schedule_id/idempotency_key", started_at, started)
        if record.state == _FIRED:
            return self._refuse("cancel", "schedule already fired; cannot cancel", record, started_at, started)
        if not self._move(record, _CANCELLED, _SCHEDULED, _FIRING, _FAILED, _CANCELLED):
            return self._refuse("cancel", "schedule already fired; cannot cancel", record, started_at, started)
        self._emit_trace("cancel", {"schedule_id": record.schedule_id}, "ok", started_at, started)
        return BlockResult.ok(
            data={
                "schedule": record.to_dict(),
                **spans_payload([Span("schedule", _schedule_locator(record.schedule_id), "cancelled")]),
            },
        ).to_dict()

    # -- health -------------------------------------------------------------

    def _health(self) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        counts: Dict[str, int] = {}
        everything = self._read()
        for s in everything:
            counts[s.state] = counts.get(s.state, 0) + 1
        self._emit_trace("health", {"total": len(everything)}, "ok", started_at, started)
        return BlockResult.ok(
            data={
                "total": len(everything),
                "durable": self._durable,
                "by_state": counts,
                "executor_wired": self._executor is not None,
                "max_notify_retries": int(self.config.get("max_notify_retries") or 0),
                **spans_payload([]),
            },
        ).to_dict()

    # -- helpers ------------------------------------------------------------

    def _locate(self, payload: Dict[str, Any]) -> Optional[Schedule]:
        """The one schedule that every name given for it names: an id and a key of two different ones name none."""
        sid, idem = payload.get("schedule_id"), payload.get("idempotency_key")
        named = []
        if sid is not None:
            number = int(sid[4:]) if isinstance(sid, str) and sid.startswith("sch-") and sid[4:].isdecimal() and len(sid) < 20 else -1
            named.append(self._read("number=?", number))
        if idem is not None:
            named.append(self._read("idempotency_key=?", idem.strip()) if isinstance(idem, str) else [])
        if not named or not all(named) or len({found[0].schedule_id for found in named}) != 1:
            return None
        return named[0][0]

    @staticmethod
    def _now(payload: Dict[str, Any]) -> Optional[datetime]:
        given = payload.get("now")
        return datetime.now(timezone.utc) if given is None else _parse_iso(given)

    def _emit_trace(
        self, call: str, arguments: Dict[str, Any], result: str, started_at: str,
        started: float, *, attempts: Optional[int] = None,
    ) -> None:
        self._trace_log.append(
            TraceEvent(
                call=call,
                arguments=arguments,
                result=result,
                started_at=started_at,
                duration_ms=int((time.time() - started) * 1000),
                attempts=attempts,
            )
        )

    def _fail(self, call: str, reason: str, started_at: str, started: float) -> Dict:
        self._emit_trace(call, {"action": call}, "failed", started_at, started)
        return BlockResult.failed(reason, data=spans_payload([])).to_dict()

    def _refuse(self, call: str, reason: str, record: Schedule, started_at: str, started: float) -> Dict:
        self._emit_trace(call, {"schedule_id": record.schedule_id}, "refused", started_at, started)
        return BlockResult.refused(
            reason,
            data={"schedule": record.to_dict(), **spans_payload([])},
        ).to_dict()
