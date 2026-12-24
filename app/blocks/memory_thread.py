"""Thread-scoped memory with provenance, retention and taint.

An INDEPENDENT, self-contained Store block. It imports no other block. It
follows the existing memory contract's shape (write / read / list, namespaced)
but keeps its own thread-scoped store, and adds the governance every memory item
needs: a provenance category, a retention rule, a taint label, and a citation
check for figures.

WHAT IT DOES
------------
``write``  Store an item under a thread with a provenance category and a
    retention rule. Taint propagates: an item ``derived_from`` a protected or
    already-tainted item is itself tainted, and that label is stored on the item
    so it survives into every later read. A figure-bearing item is marked
    ``uncitable`` unless it carries a span-reference citation — memory is never a
    source of figures without a valid citation.

``read``   Return a thread's items (or one item) with their taint and citability
    labels intact. Reading never launders taint.

``list``   Summarise a thread's items: ids, categories, retention, taint,
    citability.

``forget`` Delete a thread, or only its items with one retention rule.

``health`` Report store size without exposing content.

WHERE IT IS KEPT
----------------
Give the block ``config={"store_path": "<file>"}``: the items live in that SQLite
file and survive a restart. Without it they live in memory, are lost when the
program stops, and every answer says ``"durable": false``.

FAIL CLOSED
-----------
An unknown action, a missing thread id, an unknown provenance category or
retention rule, or a ``derived_from`` that names an item in another thread are
explicit refusals — never a quiet success.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.block_result import BlockResult
from app.core.universal_base import UniversalBlock

_ACTIONS = ("write", "read", "list", "forget", "health")

#: Where an item came from. ``protected`` is the one that spreads taint: an item
#: derived from a protected read must stay tainted wherever it is later loaded.
PROVENANCE_CATEGORIES = ("user_input", "derived", "retrieved", "protected", "system")

#: How long an item may be kept. (The product ends a session with ``forget``.)
RETENTION_RULES = ("ephemeral", "session", "durable")

#: A citation must be a span reference: a non-empty locator string.
_SPAN_REF_RE = re.compile(r"\S")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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
    return {"spans": [], "no_span": "no memory item was touched"}


def _item_locator(thread_id: str, item_id: str) -> str:
    return "thread:%s/item:%s" % (thread_id, item_id)


# --------------------------------------------------------------------------
# Memory item (vendored)
# --------------------------------------------------------------------------


@dataclass
class MemoryItem:
    item_id: str
    thread_id: str
    content: Any
    provenance_category: str
    retention_rule: str
    tainted: bool
    taint_reason: Optional[str]
    is_figure: bool
    citation: Optional[str]
    uncitable: bool
    created_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "item_id": self.item_id,
            "thread_id": self.thread_id,
            "content": self.content,
            "provenance_category": self.provenance_category,
            "retention_rule": self.retention_rule,
            "tainted": self.tainted,
            "taint_reason": self.taint_reason,
            "is_figure": self.is_figure,
            "citation": self.citation,
            "uncitable": self.uncitable,
            "created_at": self.created_at,
        }

    def summary(self) -> Dict[str, Any]:
        return {
            "item_id": self.item_id,
            "provenance_category": self.provenance_category,
            "retention_rule": self.retention_rule,
            "tainted": self.tainted,
            "is_figure": self.is_figure,
            "uncitable": self.uncitable,
        }


def _holds_a_number(content: Any) -> bool:
    """A number, or a digit in a text, at any depth of the content."""
    if isinstance(content, bool) or content is None:
        return False
    if isinstance(content, (int, float)):
        return True
    if isinstance(content, dict):
        return any(_holds_a_number(value) for value in content.values())
    if isinstance(content, (list, tuple)):
        return any(_holds_a_number(value) for value in content)
    return any(c.isdigit() for c in str(content))


def _valid_citation(citation: Any) -> bool:
    """A citation counts only if it is a non-empty span-reference string."""
    return isinstance(citation, str) and bool(_SPAN_REF_RE.search(citation))


# --------------------------------------------------------------------------
# The block
# --------------------------------------------------------------------------


class MemoryThreadBlock(UniversalBlock):
    """Thread-scoped memory: write/read/list with provenance, retention, taint."""

    name = "memory_thread"
    version = "1.0.0"
    description = (
        "Thread-scoped memory over the memory contract (write/read/list). Each "
        "item carries a provenance category, retention rule and taint label; "
        "taint propagates from protected/derived sources across loads; a "
        "figure-bearing item is uncitable without a span-reference citation. "
        "Content that holds a number bears a figure, unless is_figure says it does not."
    )
    layer = 2
    tags = ["memory", "thread", "provenance", "taint"]
    requires: List[str] = []
    # The thread, and every other field, may be said beside the input, and then holds.
    one_call = True

    default_config: Dict[str, Any] = {
        # The SQLite file the items are kept in. None: in memory only.
        "store_path": None,
    }

    ui_schema: Dict[str, Any] = {
        "input": {"type": "json", "placeholder": "{'action': 'write', 'thread_id': '...'}"},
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
            "CREATE TABLE IF NOT EXISTS memory_thread_items (number INTEGER PRIMARY KEY AUTOINCREMENT, "
            "thread_id TEXT NOT NULL, content TEXT NOT NULL, provenance_category TEXT NOT NULL, retention_rule TEXT NOT NULL, "
            "tainted INTEGER NOT NULL, taint_reason TEXT, is_figure INTEGER NOT NULL, citation TEXT, uncitable INTEGER NOT NULL, "
            "created_at TEXT NOT NULL)"
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS memory_thread_by_thread ON memory_thread_items (thread_id)")

    def items(self) -> List[Dict[str, Any]]:
        return [i.to_dict() for i in self._select()]

    def close(self) -> None:
        self._db.close()

    # -- the store ----------------------------------------------------------

    def _select(self, where: str = "1=1", *values: Any) -> List[MemoryItem]:
        with self._lock:
            rows = self._db.execute(
                "SELECT number, thread_id, content, provenance_category, retention_rule, tainted, taint_reason, is_figure, "
                "citation, uncitable, created_at FROM memory_thread_items WHERE " + where + " ORDER BY number", values,
            ).fetchall()
        return [
            MemoryItem("mem-%d" % r[0], r[1], json.loads(r[2]), r[3], r[4], bool(r[5]), r[6], bool(r[7]), r[8], bool(r[9]), r[10])
            for r in rows
        ]

    def _item(self, item_id: Any) -> Optional[MemoryItem]:
        text = str(item_id)
        if not (text.startswith("mem-") and text[4:].isdecimal() and len(text) < 20):
            return None
        found = self._select("number=?", int(text[4:]))
        return found[0] if found else None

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

        if action == "write":
            return self._write(payload)
        if action == "read":
            return self._read(payload)
        if action == "list":
            return self._list(payload)
        if action == "forget":
            return self._forget(payload)
        return self._health()

    # -- write --------------------------------------------------------------

    def _write(self, payload: Dict[str, Any]) -> Dict:
        thread_id = str(payload.get("thread_id") or "").strip()
        if not thread_id:
            return BlockResult.failed("write needs a thread_id", data=spans_payload([])).to_dict()
        if "content" not in payload:
            return BlockResult.failed("write needs content", data=spans_payload([])).to_dict()
        content = payload["content"]
        if content is None or content == {} or content == [] or (isinstance(content, str) and not content.strip()):
            return BlockResult.failed("write needs content: it is empty", data=spans_payload([])).to_dict()
        try:
            stored_content = json.dumps(content, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            return BlockResult.failed(
                "content must be text, numbers, lists or records that JSON can hold", data=spans_payload([])
            ).to_dict()

        category = payload.get("provenance_category")
        if category not in PROVENANCE_CATEGORIES:
            return BlockResult.failed(
                "provenance_category %r is not one of %s"
                % (category, ", ".join(PROVENANCE_CATEGORIES)),
                data=spans_payload([]),
            ).to_dict()
        retention = payload.get("retention_rule")
        if retention not in RETENTION_RULES:
            return BlockResult.failed(
                "retention_rule %r is not one of %s" % (retention, ", ".join(RETENTION_RULES)),
                data=spans_payload([]),
            ).to_dict()

        # Taint propagation. An item is tainted if it is declared protected, if
        # it is explicitly flagged, or if any source it is derived from is
        # tainted or protected. derived_from must name items in this thread.
        tainted = bool(payload.get("tainted")) or category == "protected"
        taint_reason: Optional[str] = None
        if category == "protected":
            taint_reason = "written as a protected item"
        elif tainted:
            taint_reason = "explicitly flagged tainted"

        derived_from = payload.get("derived_from") or []
        if derived_from and not isinstance(derived_from, list):
            return BlockResult.failed("derived_from must be a list of item ids", data=spans_payload([])).to_dict()
        for src_id in derived_from:
            src = self._item(src_id)
            if src is None:
                return BlockResult.failed(
                    "derived_from names unknown item %r" % src_id, data=spans_payload([])
                ).to_dict()
            if src.thread_id != thread_id:
                return BlockResult.failed(
                    "derived_from item %r belongs to another thread" % src_id,
                    data=spans_payload([]),
                ).to_dict()
            if src.tainted or src.provenance_category == "protected":
                tainted = True
                taint_reason = "derived from tainted/protected item %s" % src.item_id

        # Figure citability. A figure with no valid span-reference citation is
        # stored but marked uncitable: it may never be a figure source.
        # Content that holds a number is a figure unless is_figure says it is
        # not (a drawing's number, a date).
        said = payload.get("is_figure")
        if said is not None and not isinstance(said, bool):
            return BlockResult.failed("is_figure must be true or false", data=spans_payload([])).to_dict()
        is_figure = _holds_a_number(content) if said is None else said
        citation = payload.get("citation")
        citation = citation if _valid_citation(citation) else None
        uncitable = bool(is_figure and citation is None)

        created_at = _utc_now_iso()
        with self._lock:
            number = self._db.execute(
                "INSERT INTO memory_thread_items (thread_id, content, provenance_category, retention_rule, tainted, taint_reason, "
                "is_figure, citation, uncitable, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (thread_id, stored_content, category, retention, tainted, taint_reason, is_figure, citation, uncitable, created_at),
            ).lastrowid
        item_id = "mem-%d" % number
        item = MemoryItem(
            item_id=item_id,
            thread_id=thread_id,
            content=content,
            provenance_category=category,
            retention_rule=retention,
            tainted=tainted,
            taint_reason=taint_reason,
            is_figure=is_figure,
            citation=citation,
            uncitable=uncitable,
            created_at=created_at,
        )
        return BlockResult.ok(
            data={"item": item.to_dict(), "durable": self._durable, **spans_payload([Span("memory_item", _item_locator(thread_id, item_id), "written")])},
        ).to_dict()

    # -- read ---------------------------------------------------------------

    def _read(self, payload: Dict[str, Any]) -> Dict:
        thread_id = str(payload.get("thread_id") or "").strip()
        if not thread_id:
            return BlockResult.failed("read needs a thread_id", data=spans_payload([])).to_dict()

        item_id = payload.get("item_id")
        if item_id is not None:
            item = self._item(item_id)
            if item is None or item.thread_id != thread_id:
                return BlockResult.failed(
                    "no item %r in thread %r" % (item_id, thread_id), data=spans_payload([])
                ).to_dict()
            # Reading never clears taint — the stored label is returned as-is.
            return BlockResult.ok(
                data={"items": [item.to_dict()], **spans_payload([Span("memory_item", _item_locator(thread_id, item.item_id), "read")])},
            ).to_dict()

        items = self._select("thread_id=?", thread_id)
        spans = [Span("memory_item", _item_locator(thread_id, i.item_id), "read") for i in items]
        return BlockResult.ok(
            data={
                "items": [i.to_dict() for i in items],
                "durable": self._durable,
                "citable_figures": [i.item_id for i in items if i.is_figure and not i.uncitable],
                "uncitable_figures": [i.item_id for i in items if i.is_figure and i.uncitable],
                **spans_payload(spans),
            },
        ).to_dict()

    # -- list ---------------------------------------------------------------

    def _list(self, payload: Dict[str, Any]) -> Dict:
        thread_id = str(payload.get("thread_id") or "").strip()
        if not thread_id:
            return BlockResult.failed("list needs a thread_id", data=spans_payload([])).to_dict()
        items = self._select("thread_id=?", thread_id)
        spans = [Span("memory_item", _item_locator(thread_id, i.item_id)) for i in items]
        return BlockResult.ok(
            data={
                "thread_id": thread_id,
                "count": len(items),
                "tainted_count": sum(1 for i in items if i.tainted),
                "items": [i.summary() for i in items],
                **spans_payload(spans),
            },
        ).to_dict()

    # -- forget -------------------------------------------------------------

    def _forget(self, payload: Dict[str, Any]) -> Dict:
        thread_id = str(payload.get("thread_id") or "").strip()
        if not thread_id:
            return BlockResult.failed("forget needs a thread_id", data=spans_payload([])).to_dict()
        rule = payload.get("retention_rule")
        if rule is not None and rule not in RETENTION_RULES:
            return BlockResult.failed(
                "retention_rule %r is not one of %s" % (rule, ", ".join(RETENTION_RULES)), data=spans_payload([])
            ).to_dict()
        with self._lock:
            gone = self._db.execute(
                "DELETE FROM memory_thread_items WHERE thread_id=? AND (? IS NULL OR retention_rule=?)", (thread_id, rule, rule)
            ).rowcount
        return BlockResult.ok(data={"thread_id": thread_id, "forgotten": gone, **spans_payload([])}).to_dict()

    # -- health -------------------------------------------------------------

    def _health(self) -> Dict:
        everything = self._select()
        total = len(everything)
        return BlockResult.ok(
            data={
                "threads": len({i.thread_id for i in everything}),
                "durable": self._durable,
                "items": total,
                "tainted_items": sum(1 for i in everything if i.tainted),
                "uncitable_figures": sum(1 for i in everything if i.is_figure and i.uncitable),
                **spans_payload([]),
            },
        ).to_dict()
