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
    ``now`` and which have not yet fired. Reads nothing external.

``fire``      Fire a due schedule by running a wired executor. **No model is in
    the execution path** — the executor is plain code. Firing is idempotent: a
    schedule fires once; firing it again is suppressed by its idempotency key and
    the executor is not called twice. The notify/execute step may be retried a
    bounded number of times; the durable state write that marks the schedule
    fired happens once and is never retried. Exactly one trace event per
    execution.

``cancel``    Mark a scheduled trigger cancelled so it will not fire.

``health``    Report store size and wiring without firing anything.

FAIL CLOSED
-----------
An unknown action, a malformed schedule, a fire with no executor wired, or a
fire of a schedule that is not due are explicit refusals — never a quiet
success and never a fabricated execution.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.block_result import BlockResult
from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)

_ACTIONS = ("schedule", "due", "fire", "cancel", "health")

# States a schedule moves through. Writes between them happen once each.
_SCHEDULED = "scheduled"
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
        "Durable per-record scheduler. Stores trigger time, payload reference "
        "and idempotency key; code fires the trigger with no model in the path; "
        "bounded retries on notify only; duplicate suppression by idempotency "
        "key; one trace event per execution."
    )
    layer = 2
    tags = ["scheduler", "jobs", "workflow"]
    requires: List[str] = []

    default_config: Dict[str, Any] = {
        # Bounded retries for the notify/execute step only. The durable state
        # write is never retried.
        "max_notify_retries": 2,
    }

    ui_schema: Dict[str, Any] = {
        "input": {"type": "json", "placeholder": "{'action': 'schedule', ...}"},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        # Durable store (per block instance / wired backend). In a live
        # deployment a persistent backend is wired; the contract is the same.
        self._store: Dict[str, Schedule] = {}
        self._by_idem: Dict[str, str] = {}
        self._executor: Optional[Executor] = None
        self._trace_log: List[TraceEvent] = []
        self._seq = 0

    # -- wiring -------------------------------------------------------------

    def wire_executor(self, executor: Executor) -> None:
        self._executor = executor

    def trace_events(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self._trace_log]

    def schedules(self) -> List[Dict[str, Any]]:
        return [s.to_dict() for s in self._store.values()]

    # -- dispatch -----------------------------------------------------------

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
            return self._fire(payload)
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

        # Duplicate suppression: the first schedule for a key stands.
        if idem in self._by_idem:
            existing = self._store[self._by_idem[idem]]
            self._emit_trace("schedule", {"idempotency_key": idem}, "suppressed_duplicate", started_at, started)
            return BlockResult.ok(
                data={
                    "suppressed": True,
                    "schedule": existing.to_dict(),
                    **spans_payload([Span("schedule", _schedule_locator(existing.schedule_id), "existing")]),
                },
            ).to_dict()

        self._seq += 1
        schedule_id = "sch-%d" % self._seq
        record = Schedule(
            schedule_id=schedule_id,
            trigger_at=_parse_iso(trigger_at).isoformat(),
            payload_ref=payload_ref.strip(),
            idempotency_key=idem,
        )
        self._store[schedule_id] = record           # one write
        self._by_idem[idem] = schedule_id
        self._emit_trace("schedule", {"schedule_id": schedule_id}, "ok", started_at, started)
        return BlockResult.ok(
            data={
                "suppressed": False,
                "schedule": record.to_dict(),
                **spans_payload([Span("schedule", _schedule_locator(schedule_id), "created")]),
            },
        ).to_dict()

    # -- due ----------------------------------------------------------------

    def _due(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        now = _parse_iso(payload.get("now")) or datetime.now(timezone.utc)
        due = [
            s for s in self._store.values()
            if s.state == _SCHEDULED and _parse_iso(s.trigger_at) <= now
        ]
        spans = [Span("schedule", _schedule_locator(s.schedule_id), "due") for s in due]
        self._emit_trace("due", {"count": len(due)}, "ok", started_at, started)
        return BlockResult.ok(
            data={"due": [s.to_dict() for s in due], **spans_payload(spans)},
        ).to_dict()

    # -- fire (one execution) ----------------------------------------------

    def _fire(self, payload: Dict[str, Any]) -> Dict:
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

        now = _parse_iso(payload.get("now")) or datetime.now(timezone.utc)
        if _parse_iso(record.trigger_at) > now:
            return self._refuse("fire", "schedule is not due yet", record, started_at, started)

        if self._executor is None:
            return self._fail(
                "fire", "no executor is wired; refusing to report a trigger that did not run",
                started_at, started,
            )

        # Bounded retries on the notify/execute step ONLY.
        max_retries = int(self.config.get("max_notify_retries") or 0)
        last_error: Optional[str] = None
        result_value: Any = None
        succeeded = False
        for attempt in range(1, max_retries + 2):  # 1 try + max_retries
            record.attempts = attempt
            try:
                result_value = self._executor(record.payload_ref)
                succeeded = True
                break
            except Exception as exc:
                last_error = str(exc)

        # The durable state write happens ONCE here, not inside the retry loop.
        if succeeded:
            record.state = _FIRED
            record.fired_at = _utc_now_iso()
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

        record.state = _FAILED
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
        record.state = _CANCELLED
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
        for s in self._store.values():
            counts[s.state] = counts.get(s.state, 0) + 1
        self._emit_trace("health", {"total": len(self._store)}, "ok", started_at, started)
        return BlockResult.ok(
            data={
                "total": len(self._store),
                "by_state": counts,
                "executor_wired": self._executor is not None,
                "max_notify_retries": int(self.config.get("max_notify_retries") or 0),
                **spans_payload([]),
            },
        ).to_dict()

    # -- helpers ------------------------------------------------------------

    def _locate(self, payload: Dict[str, Any]) -> Optional[Schedule]:
        sid = payload.get("schedule_id")
        if isinstance(sid, str) and sid in self._store:
            return self._store[sid]
        idem = payload.get("idempotency_key")
        if isinstance(idem, str) and idem in self._by_idem:
            return self._store[self._by_idem[idem]]
        return None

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
