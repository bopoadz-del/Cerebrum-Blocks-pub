"""Connector: sheet write — typed row/cell writes with a pre-write diff.

An INDEPENDENT, self-contained Store block. It imports no other block; its
egress classification, consent hook, destination allowlist, per-write trace
event, the ``spans[]`` / ``no_span`` convention (with a row-kind span and a
stable locator), and its deny-path audit record are all defined here.

WHAT IT DOES
------------
``diff``    Stage a set of *typed* cell updates against a target and return the
    before/after preview the caller must see before anything is written. No
    write happens. The stage is identified by a deterministic ``stage_id`` over
    its content.

``commit``  Apply a previously staged diff — and only a diff whose ``stage_id``
    still matches its content, so a caller can never commit something it did not
    preview. Commit is egress-classed: the target is checked against an
    allowlist and a consent hook before anything leaves; a denial writes an
    audit record and returns ``DENIED``. An applied write emits one ``row`` span
    per touched row with a stable locator, and one trace event.

``health``  Report configuration without writing.

TYPED ONLY
----------
Every cell update declares a ``type`` (``string``/``number``/``boolean``/
``date``) and a value that matches it. A free-text or untyped write is refused:
this block does not write arbitrary prose into a sheet.

STABLE LOCATORS
---------------
A row is addressed by a caller-supplied stable ``row_key``, never by a volatile
array index, so a span locator reconstructs the same cell across runs.

WHO SAYS WHAT
-------------
The input may be what a request sent; what stands beside it is the product's.
A field said in both must be the same in both, or the call is refused. The
provider and the allowlist are the product's settings alone.

FAIL CLOSED
-----------
Unknown provider, empty allowlist, missing consent, a commit with no writer
transport, a write the provider did not confirm, or a stage that no longer
matches its content are explicit refusals — never a quiet success. No secret enters code, trace, or audit record.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.block_result import BlockResult
from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Egress classification (vendored)
# --------------------------------------------------------------------------

EGRESS_CLASS = "sheet.write"

_ACTIONS_EGRESS: Dict[str, bool] = {
    "diff": False,   # a preview; writes nothing
    "commit": True,  # the egress
    "health": False,
}

#: The cell value types this block will write. A write of any other shape, or
#: of an untyped / free-text value, is refused.
_CELL_TYPES = ("string", "number", "boolean", "date")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


# --------------------------------------------------------------------------
# spans[] / no_span (vendored) — row-kind span with a stable locator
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
    return {"spans": [], "no_span": "no row was written"}


def _name(value: Any) -> str:
    """A name written as text; anything else is no name."""
    return value.strip() if isinstance(value, str) else ""


def _row_locator(target: str, row_key: str) -> str:
    """A stable, reconstructable address for a row — never an array index."""
    return "sheet:%s/row:%s" % (target, row_key)


# --------------------------------------------------------------------------
# Trace event (vendored)
# --------------------------------------------------------------------------

_SECRET_HINT = re.compile(
    r"(token|secret|password|authorization|auth|api[-_]?key|bearer|cookie|credential)",
    re.IGNORECASE,
)


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, val in value.items():
            if _SECRET_HINT.search(str(key)):
                out[key] = "[redacted]"
            else:
                out[key] = _redact(val)
        return out
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TraceEvent:
    call: str
    arguments: Dict[str, Any]
    result: str
    started_at: str
    duration_ms: int
    consent_decision: Optional[str] = None
    egress_class: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        event: Dict[str, Any] = {
            "call": self.call,
            "arguments": _redact(self.arguments),
            "result": self.result,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
        }
        if self.egress_class is not None:
            event["egress_class"] = self.egress_class
        if self.consent_decision is not None:
            event["consent_decision"] = self.consent_decision
        return event


# --------------------------------------------------------------------------
# Deny-path audit record (vendored)
# --------------------------------------------------------------------------


@dataclass
class AuditRecord:
    action: str
    target_fingerprint: str
    decision: str
    reason: str
    at: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "target_fingerprint": self.target_fingerprint,
            "decision": self.decision,
            "reason": self.reason,
            "at": self.at,
        }


def _fingerprint(target: str) -> str:
    return "target:" + hashlib.sha256(target.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------
# Consent + allowlist gates (vendored)
# --------------------------------------------------------------------------

ConsentHook = Callable[[str, Dict[str, Any]], Optional[bool]]


#: What each action takes beside the product's settings. Anything else is refused by its name.
_TAKES = {"diff": ("target", "updates", "current"), "commit": ("target", "stage_id", "staged_updates"), "health": ()}


def _strange(action: str, fields: Dict[str, Any], settings: Any) -> Optional[str]:
    """Why a field this action does not have is refused, or None."""
    if action == "receive" and "payload" not in fields:
        return None
    strange = sorted(str(k)[:60] for k in fields if k not in (*_TAKES[action], *settings, "action"))
    return "%s does not take %s; it takes %s" % (action, ", ".join(strange), ", ".join(_TAKES[action]) or "nothing") if strange else None


def _one_call(inside: Any, beside: Dict[str, Any], settings: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """The call's fields from both places, and why it is refused.

    ``beside`` is what the product says, ``inside`` (the input) may be what a request sent. A field in both must say
    the same in both. ``settings`` are the product's alone: a call may repeat one, never change it.
    """
    if inside is None:
        inside = {}
    if not isinstance(inside, dict):
        return dict(beside), "the input must be an object, not %s" % type(inside).__name__
    said = {k: v for k, v in beside.items() if not (k == "action" and v is None)}
    for name in sorted(set(inside) & set(said), key=str):
        if type(inside[name]) is not type(said[name]) or inside[name] != said[name]:
            return {**inside, **said}, "%r is said in the input and differently beside it; what the product says is not the input's to change" % name
    fields = {**inside, **said}
    for name, set_to in settings.items():
        if name in fields and fields[name] != set_to:
            return fields, "%r is a setting of the product; a call cannot change it" % name
    return fields, None


def _allowlist(value: Any, name: str) -> Tuple[List[str], Optional[str]]:
    """The entries, or what is wrong with them. A text is not taken apart into its letters, and ``*`` by itself, which
    a list split in the wrong place holds, is refused: ``re:.*`` is how a product says "everything"."""
    if value is None:
        return [], None
    if not isinstance(value, (list, tuple)):
        return [], "%s must be a list of texts, not %s" % (name, type(value).__name__)
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            return [], "%s holds %r; every entry is a text" % (name, entry)
        if entry.strip() == "*":
            return [], "%s holds '*' alone, which would allow everything; write 're:.*' if that is meant" % name
        if entry.startswith("re:"):
            try:
                re.compile(entry[3:])
            except re.error as exc:
                return [], "%s holds %r, which is not a pattern: %s" % (name, entry, exc)
    return list(value), None


def _allowlist_match(target: str, allowlist: List[str]) -> bool:
    for entry in allowlist:
        if entry.startswith("re:"):
            if re.fullmatch(entry[3:], target):
                return True
        elif entry.endswith("*"):
            if target.startswith(entry[:-1]):
                return True
        elif entry == target:
            return True
    return False


# --------------------------------------------------------------------------
# Typed cell model (vendored)
# --------------------------------------------------------------------------


def _type_ok(declared: str, value: Any) -> bool:
    """A value is writable only if it matches its declared cell type."""
    if declared == "string":
        return isinstance(value, str)
    if declared == "number":
        try:
            return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        except OverflowError:  # a whole number no sheet can hold
            return False
    if declared == "boolean":
        return isinstance(value, bool)
    if declared == "date":
        if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
            return False
        try:
            return bool(date.fromisoformat(value))
        except ValueError:  # 31 February, month 13
            return False
    return False


@dataclass
class CellUpdate:
    row_key: str
    column: str
    value: Any
    type: str

    def key(self) -> Tuple[str, str]:
        return (self.row_key, self.column)


def _parse_updates(raw: Any) -> Tuple[List[CellUpdate], Optional[str]]:
    """Parse + validate the typed updates. Returns (updates, error)."""
    if not isinstance(raw, list) or not raw:
        return [], "updates must be a non-empty list of typed cell updates"
    updates: List[CellUpdate] = []
    seen: set[Tuple[str, str]] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            return [], "update[%d] must be an object" % i
        row_key = item.get("row_key")
        column = item.get("column")
        declared = item.get("type")
        if not isinstance(row_key, str) or not row_key.strip():
            return [], "update[%d] needs a stable string row_key" % i
        if not isinstance(column, str) or not column.strip():
            return [], "update[%d] needs a column name" % i
        if declared not in _CELL_TYPES:
            return [], "update[%d] type %r is not one of %s (free-text/untyped " \
                       "writes are refused)" % (i, declared, ", ".join(_CELL_TYPES))
        if "value" not in item:
            return [], "update[%d] has no value" % i
        value = item["value"]
        if not _type_ok(declared, value):
            return [], "update[%d] value does not match declared type %r" % (i, declared)
        cu = CellUpdate(row_key.strip(), column.strip(), value, declared)
        if cu.key() in seen:
            return [], "update[%d] repeats cell (%s,%s)" % (i, cu.row_key, cu.column)
        seen.add(cu.key())
        updates.append(cu)
    return updates, None


# --------------------------------------------------------------------------
# Provider adapters (vendored)
# --------------------------------------------------------------------------


class SheetAdapter(ABC):
    name = "base"

    @abstractmethod
    def shape_write(self, target: str, updates: List[CellUpdate]) -> Dict[str, Any]:
        """Shape staged updates into the provider's write request."""


class GoogleSheetsAdapter(SheetAdapter):
    """First adapter. Shapes typed cell updates into a Google Sheets-style
    batched value update keyed by the caller's stable row_key + column."""

    name = "google_sheets"

    def shape_write(self, target: str, updates: List[CellUpdate]) -> Dict[str, Any]:
        return {
            "spreadsheet": target,
            "value_input_option": "RAW",
            "data": [
                {
                    "row_key": u.row_key,
                    "column": u.column,
                    "value": u.value,
                    "type": u.type,
                }
                for u in updates
            ],
        }


_PROVIDERS: Dict[str, Callable[[], SheetAdapter]] = {
    "google_sheets": GoogleSheetsAdapter,
}

#: A writer transport applies a shaped request and returns what came of it. It
#: is the product's own code, so it knows its provider's answer; this block does
#: not guess at it. The dict it returns confirms the write with either of
#:
#:   ``ok``            the value True itself, once every cell stands in the sheet
#:   ``updatedCells``  the number of cells the provider says it wrote; it must be
#:                     the number of cells in ``request["data"]``
#:
#: With both given, both must hold. Anything else, a refusal, a status in words
#: or a part of the cells, is answered "the provider did not confirm the write".
#: ``error`` or ``errors`` with something in it takes a confirmation back, and so
#: does a ``status`` that is no word for done, a ``success`` or ``complete`` that
#: is not true, or something in ``failed``, ``skipped`` or ``partial``. Other
#: fields go to the caller as ``provider_response``. Absent a transport, commit
#: fails closed.
Transport = Callable[[str, Dict[str, Any]], Dict[str, Any]]


#: Words and numbers of a status that go with a write that was done.
_DONE = frozenset({"ok", "success", "succeeded", "successful", "done", "complete", "completed", "written", "updated", "saved"})


def _speaks_against(response: Dict[str, Any]) -> bool:
    """Whether another field of the answer says that not all of it was written."""
    if any(response.get(name) for name in ("error", "errors", "failed", "failures", "skipped", "partial")):
        return True
    if any(name in response and response[name] is not True for name in ("success", "succeeded", "complete", "completed")):
        return True
    for name in ("status", "state", "status_code"):
        said = response.get(name)
        if isinstance(said, str) and said.strip().isdigit():
            said = int(said)
        if said is None or said is True or isinstance(said, str) and said.strip().lower() in _DONE:
            continue
        if isinstance(said, bool) or not isinstance(said, int) or not 200 <= said < 300 or said in (202, 207):  # taken but not done; done in part
            return True
    return False


def _confirmed(response: Any, cells: int) -> bool:
    """Whether the transport's answer says that all the cells were written (see :data:`Transport`)."""
    if not isinstance(response, dict) or _speaks_against(response):
        return False
    said = []
    if "ok" in response:
        said.append(response["ok"] is True)
    if "updatedCells" in response:
        count = response["updatedCells"]
        said.append(isinstance(count, int) and not isinstance(count, bool) and count == cells)
    return bool(said) and all(said)


# --------------------------------------------------------------------------
# Staging (vendored) — pre-write diff then separate commit
# --------------------------------------------------------------------------


def _stage_id(target: str, updates: List[CellUpdate]) -> str:
    """Deterministic id over the exact staged content.

    Commit recomputes this from the changes it is handed; a mismatch means the
    caller is trying to commit something it never previewed, and is refused.
    """
    canonical = json.dumps(
        {
            "target": target,
            "updates": [
                {"row_key": u.row_key, "column": u.column, "value": u.value, "type": u.type}
                for u in sorted(updates, key=lambda c: (c.row_key, c.column))
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return "stage:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


# --------------------------------------------------------------------------
# The block
# --------------------------------------------------------------------------


class ConnectorSheetWriteBlock(UniversalBlock):
    """Provider-agnostic typed sheet writer: pre-write diff, then gated commit."""

    name = "connector_sheet_write"
    version = "1.0.0"
    description = (
        "Provider-agnostic typed row/cell sheet writer. Returns a pre-write "
        "diff; commit is a separate, egress-classed call gated by a target "
        "allowlist and a consent hook, and emits a row span per written row."
    )
    layer = 3
    tags = ["connector", "sheet", "records", "egress"]
    requires: List[str] = []
    server_words = ()  # a word it does not know is refused, the server's too

    default_config: Dict[str, Any] = {
        "provider": "google_sheets",
        "target_allowlist": [],  # empty => deny all commits
    }

    ui_schema: Dict[str, Any] = {
        "input": {"type": "json", "placeholder": "{'action': 'diff', ...}"},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self._transport: Optional[Transport] = None
        self._consent_hook: Optional[ConsentHook] = None
        self._audit_log: List[AuditRecord] = []
        self._trace_log: List[TraceEvent] = []

    # -- wiring -------------------------------------------------------------

    def wire_transport(self, transport: Transport) -> None:
        self._transport = transport

    def wire_consent_hook(self, hook: ConsentHook) -> None:
        self._consent_hook = hook

    def audit_records(self) -> List[Dict[str, Any]]:
        return [r.to_dict() for r in self._audit_log]

    def trace_events(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self._trace_log]

    # -- dispatch -----------------------------------------------------------

    def not_one_call(self, refusal, params):
        """This block's word for what it will not do, and its reason."""
        return {**refusal, "status": "refused", "reason": refusal["error"]}

    async def process(self, input_data: Any, params: Dict[str, Any] = None) -> Dict:
        payload, refusal = _one_call(input_data, params or {}, {k: self.config.get(k) for k in self.default_config})
        said = (params or {}).get("action") or payload.get("action")
        action = said.strip() if isinstance(said, str) else ""

        if action not in _ACTIONS_EGRESS:
            return BlockResult.failed(
                "unknown action %r (supported: %s)"
                % (action, ", ".join(sorted(_ACTIONS_EGRESS))),
                data=spans_payload([]),
            ).to_dict()

        refusal = refusal or _strange(action, payload, self.default_config)
        if refusal is not None:
            if _ACTIONS_EGRESS[action]:
                target = (params or {}).get("target", payload.get("target"))
                return self._deny(action, target if isinstance(target, str) else "", refusal, _utc_now_iso(), time.time(), consent_decision="not_reached")
            return BlockResult.refused(refusal, data=spans_payload([])).to_dict()
        if action == "diff":
            return self._diff(payload)
        if action == "commit":
            return self._commit(payload)
        return self._health()

    # -- diff (preview, no write) ------------------------------------------

    def _diff(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        _, err = self._adapter()
        if err is not None:
            self._emit_trace("diff", {"action": "diff"}, "failed", started_at, started)
            return BlockResult.failed(err, data=spans_payload([])).to_dict()

        target = _name(payload.get("target"))
        if not target:
            self._emit_trace("diff", {"action": "diff"}, "config_error", started_at, started)
            return BlockResult.failed(
                "diff needs a 'target' sheet identifier", data=spans_payload([])
            ).to_dict()

        updates, perr = _parse_updates(payload.get("updates"))
        if perr is not None:
            self._emit_trace("diff", {"action": "diff", "target": target}, "failed", started_at, started)
            return BlockResult.failed(perr, data=spans_payload([])).to_dict()

        # Current values the caller supplies (a snapshot) let the diff show
        # before/after without this preview itself reaching out to the sheet.
        current = payload.get("current") or {}
        changes = []
        for u in updates:
            cell_key = "%s/%s" % (u.row_key, u.column)
            old = None
            if isinstance(current, dict):
                old = current.get(cell_key)
            changes.append(
                {
                    "row_key": u.row_key,
                    "column": u.column,
                    "old": old,
                    "new": u.value,
                    "type": u.type,
                    "changed": old != u.value,
                }
            )
        stage_id = _stage_id(target, updates)
        data = {
            "stage_id": stage_id,
            "target": target,
            "changes": changes,
            # commit echoes these back; the stage_id must still match them.
            "staged_updates": [
                {"row_key": u.row_key, "column": u.column, "value": u.value, "type": u.type}
                for u in updates
            ],
            **spans_payload([]),  # a diff writes no row
        }
        self._emit_trace("diff", {"action": "diff", "target": target}, "ok", started_at, started)
        return BlockResult.ok(data=data).to_dict()

    # -- commit (egress) ----------------------------------------------------

    def _commit(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        adapter, err = self._adapter()
        if err is not None:
            self._emit_trace(
                "commit", {"action": "commit"}, "failed", started_at, started,
                consent_decision="not_reached", egress=True,
            )
            return BlockResult.failed(err, data=spans_payload([])).to_dict()

        target = _name(payload.get("target"))
        claimed_stage = _name(payload.get("stage_id"))
        updates, perr = _parse_updates(payload.get("staged_updates"))
        if not target or not claimed_stage or perr is not None:
            self._emit_trace(
                "commit", {"action": "commit"}, "config_error", started_at, started,
                consent_decision="not_reached", egress=True,
            )
            return BlockResult.failed(
                "commit needs 'target', 'stage_id' and valid 'staged_updates' "
                "from a prior diff" + ("" if perr is None else " (%s)" % perr),
                data=spans_payload([]),
            ).to_dict()

        # Diff-before-commit: the stage must still describe exactly these changes.
        if _stage_id(target, updates) != claimed_stage:
            self._emit_trace(
                "commit", {"action": "commit", "target": target}, "stale_stage",
                started_at, started, consent_decision="not_reached", egress=True,
            )
            return BlockResult.refused(
                "stage_id does not match the staged updates; re-run diff before "
                "commit (nothing was written)",
                data=spans_payload([]),
            ).to_dict()

        # Gate 1: target allowlist (empty => deny all).
        allowlist, wrong = _allowlist(self.config.get("target_allowlist"), "target_allowlist")
        if wrong is not None or not _allowlist_match(target, allowlist):
            return self._deny("commit", target, wrong or "target not in allowlist",
                              started_at, started, consent_decision="not_reached")

        # Gate 2: consent (no hook or non-positive decision blocks the write).
        decision = self._consent_decision(target, payload)
        if decision is not True:
            reason = (
                "no consent hook is wired; write is refused"
                if self._consent_hook is None
                else "consent was not granted for this target"
            )
            return self._deny("commit", target, reason, started_at, started,
                              consent_decision="no_hook" if self._consent_hook is None else "denied")

        # Gate 3: writer transport must be wired.
        if self._transport is None:
            self._emit_trace(
                "commit", {"action": "commit", "target": target}, "unsupported",
                started_at, started, consent_decision="granted", egress=True,
            )
            return BlockResult.failed(
                "no writer transport is wired for provider %r; refusing to "
                "report a write that did not happen" % adapter.name,
                data=spans_payload([]),
            ).to_dict()

        request = adapter.shape_write(target, updates)
        try:
            response = self._transport(adapter.name, request)
        except Exception as exc:
            self._emit_trace(
                "commit", {"action": "commit", "target": target}, "failed",
                started_at, started, consent_decision="granted", egress=True,
            )
            return BlockResult.failed(
                "transport failed to write: %s" % exc, data=spans_payload([])
            ).to_dict()

        # A write counts only when the provider confirmed it.
        if not _confirmed(response, len(updates)):
            self._emit_trace(
                "commit", {"action": "commit", "target": target}, "failed",
                started_at, started, consent_decision="granted", egress=True,
            )
            return BlockResult.failed(
                "the provider did not confirm the write; see the sheet before trying again",
                data=spans_payload([]),
            ).to_dict()

        # One row span per touched row, with a stable locator.
        row_keys = []
        for u in updates:
            if u.row_key not in row_keys:
                row_keys.append(u.row_key)
        spans = [Span("row", _row_locator(target, rk), "written") for rk in row_keys]
        data = {
            "written": len(updates),
            "rows": len(row_keys),
            "provider_response": _redact(response),
            **spans_payload(spans),
        }
        self._emit_trace(
            "commit", {"action": "commit", "target": target}, "ok",
            started_at, started, consent_decision="granted", egress=True,
        )
        return BlockResult.ok(
            data=data, provenance=[{"provider": adapter.name, "transport": "wired"}]
        ).to_dict()

    # -- health -------------------------------------------------------------

    def _health(self) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        adapter, err = self._adapter()
        allowlist, wrong = _allowlist(self.config.get("target_allowlist"), "target_allowlist")
        err = err or wrong
        data = {
            "provider": self.config.get("provider"),
            "provider_supported": adapter is not None,
            "transport_wired": self._transport is not None,
            "consent_hook_wired": self._consent_hook is not None,
            "allowlist_size": len(allowlist),
            **spans_payload([]),
        }
        self._emit_trace("health", {"action": "health"}, "ok", started_at, started)
        if err is not None:
            return BlockResult.partial(err, data=data).to_dict()
        return BlockResult.ok(data=data).to_dict()

    # -- helpers ------------------------------------------------------------

    def _adapter(self) -> Tuple[Optional[SheetAdapter], Optional[str]]:
        provider = str(self.config.get("provider") or "").strip()
        if not provider:
            return None, "no provider is configured (setting 'provider')"
        factory = _PROVIDERS.get(provider)
        if factory is None:
            return None, "unsupported provider %r (supported: %s)" % (
                provider, ", ".join(sorted(_PROVIDERS)),
            )
        return factory(), None

    def _consent_decision(self, target: str, payload: Dict[str, Any]) -> Optional[bool]:
        if self._consent_hook is None:
            return None
        try:
            return self._consent_hook(target, payload)
        except Exception as exc:
            # A consent hook that errors is treated as "no decision" => deny.
            # Logged, not swallowed silently.
            logger.warning("consent hook raised; treating as no decision: %s", exc)
            return None

    def _deny(
        self, action: str, target: str, reason: str, started_at: str, started: float,
        *, consent_decision: str,
    ) -> Dict:
        record = AuditRecord(
            action=action,
            target_fingerprint=_fingerprint(target),
            decision="DENIED",
            reason=reason,
            at=_utc_now_iso(),
        )
        self._audit_log.append(record)
        self._emit_trace(
            action, {"action": action, "target": target}, "DENIED",
            started_at, started, consent_decision=consent_decision, egress=True,
        )
        return BlockResult.refused(
            reason,
            data={"decision": "DENIED", "audit": record.to_dict(), **spans_payload([])},
        ).to_dict()

    def _emit_trace(
        self, call: str, arguments: Dict[str, Any], result: str, started_at: str,
        started: float, *, consent_decision: Optional[str] = None, egress: bool = False,
    ) -> None:
        self._trace_log.append(
            TraceEvent(
                call=call,
                arguments=arguments,
                result=result,
                started_at=started_at,
                duration_ms=int((time.time() - started) * 1000),
                consent_decision=consent_decision,
                egress_class=EGRESS_CLASS if egress else None,
            )
        )
