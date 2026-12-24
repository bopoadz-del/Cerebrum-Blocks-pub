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

``propose`` What a language model wants remembered. It is no memory yet: it waits,
    with the labels ``write`` would give it, until the person it is about confirms
    or rejects it, or its time is over (``expires_in_seconds``; without one it
    waits on). No read returns it. A field named for a secret (a password, a
    token) is left out at any depth and named in the answer; a secret inside a
    sentence is not seen.

``confirm`` The person makes a proposal an item of the thread. ``reject`` ends it.
    Both are the program's to call: ``action`` and ``person_id`` are said beside
    the input, for the input may be what the model wrote, and only the person the
    proposal is for can decide. What was rejected or ran out keeps no content.

``pending`` The proposals of a thread that wait for one person, each with the
    value it would take the place of.

An item may have a ``key`` (what it is about). A later item of the same key in the
thread takes its place as the next ``version``; the earlier one stays as history,
returned with ``history: true``. Where the product declares ``allowed_keys``, a
proposal is for one of them.

``read``   Return a thread's items (or one item) with their taint and citability
    labels intact. Reading never launders taint.

``list``   Summarise a thread's items: ids, categories, retention, taint,
    citability.

``forget`` Delete a thread, or only its items with one retention rule, with the
    history and the proposals.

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
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from app.core.block_result import BlockResult
from app.core.one_call import NotOneCall
from app.core.product_says import number, terms
from app.core.universal_base import UniversalBlock

_ACTIONS = ("write", "propose", "confirm", "reject", "pending", "read", "list", "forget", "health")
#: What only the person does. The model writes the input, so these are said beside it.
_THE_PERSONS = ("confirm", "reject")

#: Where an item came from. ``protected`` is the one that spreads taint: an item
#: derived from a protected read must stay tainted wherever it is later loaded.
PROVENANCE_CATEGORIES = ("user_input", "derived", "retrieved", "protected", "system")

#: How long an item may be kept. (The product ends a session with ``forget``.)
RETENTION_RULES = ("ephemeral", "session", "durable")

#: A citation must be a span reference: a non-empty locator string.
_SPAN_REF_RE = re.compile(r"\S")


#: Words in a field's name that say its value is a secret.
_SECRET_WORDS = frozenset({"password", "passwd", "passphrase", "secret", "token", "authorization", "credential", "credentials", "apikey", "cvv"})
_SECRET_PAIRS = frozenset({("api", "key"), ("private", "key"), ("access", "key")})


def _now() -> float:
    return time.time()


def _iso(at: Optional[float]) -> Optional[str]:
    return None if at is None else datetime.fromtimestamp(at, timezone.utc).isoformat()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _names_a_secret(name: Any) -> bool:
    """By whole words of the field's name: accessToken and API_KEY do, tokens_used and secretary do not."""
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", str(name))]
    return bool(_SECRET_WORDS.intersection(words)) or any(pair in _SECRET_PAIRS for pair in zip(words, words[1:]))


def _without_secrets(value: Any, where: str = "") -> Tuple[Any, List[str]]:
    """The content less every field that holds a secret, and the paths of those."""
    if isinstance(value, dict):
        kept, out = {}, []
        for name, inner in value.items():
            path = "%s.%s" % (where, name) if where else str(name)
            if _names_a_secret(name):
                out.append(path)
                continue
            kept[name], more = _without_secrets(inner, path)
            out += more
        return kept, out
    if isinstance(value, (list, tuple)):
        parts = [_without_secrets(inner, "%s[%d]" % (where, at)) for at, inner in enumerate(value)]
        return [part for part, _ in parts], [path for _, more in parts for path in more]
    return value, []


def _empty(content: Any) -> bool:
    return content is None or content == {} or content == [] or (isinstance(content, str) and not content.strip())


def _refused(why: str) -> Dict:
    return BlockResult.failed(why, data=spans_payload([])).to_dict()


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
    #: What the item is about, and which one of that key it is.
    key: Optional[str] = None
    version: Optional[int] = None
    #: The item that took its place; it is history then.
    replaced_by: Optional[str] = None
    confirmed_by: Optional[str] = None
    confirmed_at: Optional[str] = None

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
            "key": self.key,
            "version": self.version,
            "replaced_by": self.replaced_by,
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at,
        }

    def summary(self) -> Dict[str, Any]:
        return {
            "item_id": self.item_id,
            "provenance_category": self.provenance_category,
            "retention_rule": self.retention_rule,
            "tainted": self.tainted,
            "is_figure": self.is_figure,
            "uncitable": self.uncitable,
            "key": self.key,
            "version": self.version,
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
        "Content that holds a number bears a figure, unless is_figure says it does not. "
        "What a model proposes to remember waits until the person confirms it, rejects it or "
        "its time is over; confirm and reject, and who does it, are said beside the input. "
        "An item with a key takes the place of the earlier one, which stays as history."
    )
    layer = 2
    tags = ["memory", "thread", "provenance", "taint"]
    requires: List[str] = []
    # The thread, and every other field, may be said beside the input, and then holds.
    one_call = True
    ACTIONS = _ACTIONS

    default_config: Dict[str, Any] = {
        # The SQLite file the items are kept in. None: in memory only.
        "store_path": None,
    }

    ui_schema: Dict[str, Any] = {
        "input": {"type": "json", "placeholder": "{'action': 'write', 'thread_id': '...'}"},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
        "input_fields": [
            {"name": "thread_id", "type": "string", "label": "The thread; memory never crosses from one to another"},
            {"name": "person_id", "type": "string", "label": "Whose memory a proposal is for, and who decides on it; for confirm and reject it is said beside the input",
             "required_for": ["propose", "confirm", "reject", "pending"]},
            {"name": "proposal_id", "type": "string", "label": "The proposal that is confirmed or rejected", "required_for": ["confirm", "reject"]},
            {"name": "key", "type": "string", "label": "What the item is about; a later one of the same key takes its place, and the earlier stays as history",
             "actions": ["write", "propose"]},
            {"name": "allowed_keys", "type": "array", "label": "Only beside the input: the keys a proposal may have", "actions": ["propose"]},
            {"name": "expires_in_seconds", "type": "number", "label": "How long a proposal waits; without it, until somebody decides", "actions": ["propose"]},
            {"name": "reason", "type": "string", "label": "Why it is rejected", "actions": ["reject"]},
            {"name": "history", "type": "boolean", "label": "True: also the items that later ones took the place of", "actions": ["read", "list"]},
        ],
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
        with self._at_once():
            there = {row[1] for row in self._db.execute("PRAGMA table_info(memory_thread_items)")}
            for column, kind in (("key", "TEXT"), ("version", "INTEGER"), ("replaced_by", "INTEGER"), ("confirmed_by", "TEXT"), ("confirmed_at", "TEXT")):
                if column not in there:  # a file from before there were keys
                    self._db.execute("ALTER TABLE memory_thread_items ADD COLUMN %s %s" % (column, kind))
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS memory_thread_proposals (number INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, "
                "person_id TEXT NOT NULL, state TEXT NOT NULL, item TEXT, retention_rule TEXT NOT NULL, key TEXT, proposed_at REAL NOT NULL, "
                "expires_at REAL, decided_at REAL, reason TEXT, item_number INTEGER)"
            )

    def items(self) -> List[Dict[str, Any]]:
        return [i.to_dict() for i in self._select()]

    def close(self) -> None:
        self._db.close()

    # -- the store ----------------------------------------------------------

    @contextmanager
    def _at_once(self) -> Iterator[None]:
        """What is read and then written in here is one step for every other caller, also in another process."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _select(self, where: str = "1=1", *values: Any) -> List[MemoryItem]:
        with self._lock:
            rows = self._db.execute(
                "SELECT number, thread_id, content, provenance_category, retention_rule, tainted, taint_reason, is_figure, "
                "citation, uncitable, created_at, key, version, replaced_by, confirmed_by, confirmed_at "
                "FROM memory_thread_items WHERE " + where + " ORDER BY number", values,
            ).fetchall()
        return [
            MemoryItem("mem-%d" % r[0], r[1], json.loads(r[2]), r[3], r[4], bool(r[5]), r[6], bool(r[7]), r[8], bool(r[9]), r[10],
                       r[11], r[12], None if r[13] is None else "mem-%d" % r[13], r[14], r[15])
            for r in rows
        ]

    def _current(self, thread_id: str, key: Optional[str]) -> Optional[MemoryItem]:
        """The item that stands for this key now."""
        if key is None:
            return None
        found = self._select("thread_id=? AND key=? AND replaced_by IS NULL", thread_id, key)
        return found[-1] if found else None

    def _put(self, item: Dict[str, Any], confirmed_by: Optional[str] = None) -> Tuple[MemoryItem, Optional[MemoryItem]]:
        """Store what ``_labelled`` made, inside ``_at_once``. The new item, and the one whose place it took."""
        before = self._current(item["thread_id"], item["key"])
        version = None
        if item["key"] is not None:
            version = 1 + self._db.execute(
                "SELECT COALESCE(MAX(version), 0) FROM memory_thread_items WHERE thread_id=? AND key=?", (item["thread_id"], item["key"])).fetchone()[0]
        now = _utc_now_iso()
        made = self._db.execute(
            "INSERT INTO memory_thread_items (thread_id, content, provenance_category, retention_rule, tainted, taint_reason, "
            "is_figure, citation, uncitable, created_at, key, version, confirmed_by, confirmed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (item["thread_id"], json.dumps(item["content"], ensure_ascii=False, allow_nan=False), item["provenance_category"], item["retention_rule"],
             item["tainted"], item["taint_reason"], item["is_figure"], item["citation"], item["uncitable"], now, item["key"], version,
             confirmed_by, None if confirmed_by is None else now),
        ).lastrowid
        if before is not None:
            self._db.execute("UPDATE memory_thread_items SET replaced_by=? WHERE number=?", (made, int(before.item_id[4:])))
        return self._select("number=?", made)[0], before

    def _item(self, item_id: Any) -> Optional[MemoryItem]:
        text = str(item_id)
        if not (text.startswith("mem-") and text[4:].isdecimal() and len(text) < 20):
            return None
        found = self._select("number=?", int(text[4:]))
        return found[0] if found else None

    # -- dispatch -----------------------------------------------------------

    def _one_call(self, input_data: Any, params: Any) -> Tuple[Any, Any]:
        """The input may be what the model wrote: it does not decide on its own proposals, nor say which keys there are."""
        beside = params if isinstance(params, dict) else {}
        said = input_data if isinstance(input_data, dict) else {}
        action = str(beside.get("action") or said.get("action") or "").strip()
        for name in ("action", "person_id"):
            if action in _THE_PERSONS and not beside.get(name):
                raise NotOneCall("%s is the person's to do: the program says action and person_id beside the input, and %s is not said there" % (action, name))
        if said.get("allowed_keys") is not None and beside.get("allowed_keys") is None:
            raise NotOneCall("allowed_keys is the program's to say, beside the input")
        return super()._one_call({} if input_data is None else input_data, params)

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
        if action in ("propose", "confirm", "reject", "pending"):
            try:
                return {"propose": self._propose, "pending": self._pending}.get(action, self._decide)(payload)
            except ValueError as exc:
                return _refused(str(exc))
        if action == "read":
            return self._read(payload)
        if action == "list":
            return self._list(payload)
        if action == "forget":
            return self._forget(payload)
        return self._health()

    # -- write --------------------------------------------------------------

    def _write(self, payload: Dict[str, Any]) -> Dict:
        try:
            item = self._labelled(payload, "write")
        except ValueError as exc:
            return _refused(str(exc))
        with self._at_once():
            stored, before = self._put(item)
        return BlockResult.ok(data={
            "item": stored.to_dict(), "durable": self._durable, **({"replaces": before.to_dict()} if before else {}),
            **spans_payload([Span("memory_item", _item_locator(stored.thread_id, stored.item_id), "written")]),
        }).to_dict()

    def _labelled(self, payload: Dict[str, Any], action: str) -> Dict[str, Any]:
        """What is to be remembered, with every label it will carry. ValueError says what is wrong with it."""
        thread_id = str(payload.get("thread_id") or "").strip()
        if not thread_id:
            raise ValueError("%s needs a thread_id" % action)
        if "content" not in payload:
            raise ValueError("%s needs content" % action)
        content = payload["content"]
        if _empty(content):
            raise ValueError("%s needs content: it is empty" % action)
        try:
            json.dumps(content, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("content must be text, numbers, lists or records that JSON can hold") from None
        key = payload.get("key")
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise ValueError("key must be a text that names what the item is about")

        category = payload.get("provenance_category")
        if category not in PROVENANCE_CATEGORIES:
            raise ValueError("provenance_category %r is not one of %s" % (category, ", ".join(PROVENANCE_CATEGORIES)))
        retention = payload.get("retention_rule")
        if retention not in RETENTION_RULES:
            raise ValueError("retention_rule %r is not one of %s" % (retention, ", ".join(RETENTION_RULES)))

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
            raise ValueError("derived_from must be a list of item ids")
        for src_id in derived_from:
            src = self._item(src_id)
            if src is None:
                raise ValueError("derived_from names unknown item %r" % src_id)
            if src.thread_id != thread_id:
                raise ValueError("derived_from item %r belongs to another thread" % src_id)
            if src.tainted or src.provenance_category == "protected":
                tainted = True
                taint_reason = "derived from tainted/protected item %s" % src.item_id

        # Figure citability. A figure with no valid span-reference citation is
        # stored but marked uncitable: it may never be a figure source.
        # Content that holds a number is a figure unless is_figure says it is
        # not (a drawing's number, a date).
        said = payload.get("is_figure")
        if said is not None and not isinstance(said, bool):
            raise ValueError("is_figure must be true or false")
        is_figure = _holds_a_number(content) if said is None else said
        citation = payload.get("citation")
        citation = citation if _valid_citation(citation) else None
        return {
            "thread_id": thread_id, "content": content, "provenance_category": category, "retention_rule": retention, "tainted": tainted,
            "taint_reason": taint_reason, "is_figure": is_figure, "citation": citation, "uncitable": bool(is_figure and citation is None),
            "key": None if key is None else key.strip(),
        }

    # -- what waits for the person --------------------------------------------

    @staticmethod
    def _person(payload: Dict[str, Any], action: str) -> str:
        person = payload.get("person_id")
        if isinstance(person, bool) or not isinstance(person, (str, int)) or not str(person).strip():
            raise ValueError("%s needs a person_id: whose memory it is" % action)
        return str(person).strip()

    def _end_those_out_of_time(self) -> None:
        self._db.execute(
            "UPDATE memory_thread_proposals SET state='expired', item=NULL, decided_at=expires_at WHERE state='pending' AND expires_at<=?", (_now(),))

    def _waiting(self, row: Tuple) -> Dict[str, Any]:
        """A proposal as the person sees it, with the value it would take the place of."""
        item = json.loads(row[1])
        now = self._current(item["thread_id"], item["key"])
        return {"proposal_id": "prop-%d" % row[0], "state": "pending", **item, "proposed_at": _iso(row[2]), "expires_at": _iso(row[3]),
                **({"replaces": now.to_dict()} if now else {})}

    def _propose(self, payload: Dict[str, Any]) -> Dict:
        person = self._person(payload, "propose")
        content, secrets = _without_secrets(payload.get("content"))
        if secrets and _empty(content):
            raise ValueError("nothing is proposed: the content holds only secrets (%s)" % ", ".join(secrets))
        item = self._labelled({**payload, "content": content} if "content" in payload else payload, "propose")
        allowed = terms(payload, None, self.config, ("allowed_keys",)).get("allowed_keys")
        if allowed is not None:
            if not isinstance(allowed, (list, tuple)) or not all(isinstance(k, str) for k in allowed):
                raise ValueError("allowed_keys must be a list of texts")
            if item["key"] not in allowed:
                raise ValueError("%s; what may be remembered here: %s" % (
                    "a key is needed" if item["key"] is None else "key %r is not among those declared" % item["key"], ", ".join(allowed) or "nothing"))
        now, until = _now(), None
        wait = terms(payload, None, self.config, ("expires_in_seconds",)).get("expires_in_seconds")
        if wait is not None:
            if not 0 < number(wait, "expires_in_seconds") <= 10 ** 10:
                raise ValueError("expires_in_seconds must be more than 0, and no more than 10000000000")
            until = now + float(wait)
        stored = json.dumps(item, ensure_ascii=False, allow_nan=False, sort_keys=True)
        with self._at_once():
            self._end_those_out_of_time()
            row = self._db.execute(
                "SELECT number, item, proposed_at, expires_at FROM memory_thread_proposals WHERE state='pending' AND person_id=? AND item=?",
                (person, stored)).fetchone()
            already = row is not None
            if row is None:
                made = self._db.execute(
                    "INSERT INTO memory_thread_proposals (thread_id, person_id, state, item, retention_rule, key, proposed_at, expires_at) "
                    "VALUES (?,?,'pending',?,?,?,?,?)", (item["thread_id"], person, stored, item["retention_rule"], item["key"], now, until)).lastrowid
                row = (made, stored, now, until)
            waiting = self._waiting(row)
        return BlockResult.ok(data={
            "proposal": waiting, "remembered": False, **({"already_waiting": True} if already else {}), **({"left_out": secrets} if secrets else {}),
            "durable": self._durable, **spans_payload([]),
        }).to_dict()

    def _pending(self, payload: Dict[str, Any]) -> Dict:
        thread_id = str(payload.get("thread_id") or "").strip()
        if not thread_id:
            raise ValueError("pending needs a thread_id")
        person = self._person(payload, "pending")
        with self._at_once():
            self._end_those_out_of_time()
            rows = self._db.execute(
                "SELECT number, item, proposed_at, expires_at FROM memory_thread_proposals WHERE state='pending' AND thread_id=? AND person_id=? "
                "ORDER BY number", (thread_id, person)).fetchall()
            waiting = [self._waiting(row) for row in rows]
        return BlockResult.ok(data={"proposals": waiting, "count": len(waiting), "durable": self._durable, **spans_payload([])}).to_dict()

    def _decide(self, payload: Dict[str, Any]) -> Dict:
        action = str(payload.get("action") or "").strip()
        person = self._person(payload, action)
        thread_id = str(payload.get("thread_id") or "").strip()
        said = str(payload.get("proposal_id") or "")
        if not said:
            raise ValueError("%s needs a proposal_id" % action)
        reason = payload.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("reason must be a text")
        digits = said[5:] if said.startswith("prop-") else ""
        stored = before = None
        with self._at_once():
            self._end_those_out_of_time()
            # Another person's proposal is answered as one that is not there.
            row = self._db.execute(
                "SELECT number, state, item, thread_id FROM memory_thread_proposals WHERE number=? AND person_id=?", (int(digits), person)
            ).fetchone() if digits.isdecimal() and len(digits) < 16 else None
            if row is not None and thread_id in ("", row[3]) and row[1] == "pending":
                if action == "confirm":
                    stored, before = self._put(json.loads(row[2]), confirmed_by=person)
                self._db.execute(
                    "UPDATE memory_thread_proposals SET state=?, item=NULL, decided_at=?, reason=?, item_number=? WHERE number=?",
                    ("confirmed" if stored else "rejected", _now(), reason, int(stored.item_id[4:]) if stored else None, row[0]))
        # Out here, so that what ran out stays written as such when the call is refused.
        if row is None or thread_id not in ("", row[3]):
            raise ValueError("no proposal %r of this person%s" % (said, " in thread %r" % thread_id if thread_id else ""))
        if row[1] != "pending":
            raise ValueError("the proposal is %s; only a pending one can be confirmed or rejected" % row[1])
        if stored is None:
            return BlockResult.ok(data={"proposal_id": said, "state": "rejected", "remembered": False, "durable": self._durable, **spans_payload([])}).to_dict()
        return BlockResult.ok(data={
            "proposal_id": said, "state": "confirmed", "remembered": True, "item": stored.to_dict(), "durable": self._durable,
            **({"replaces": before.to_dict()} if before else {}),
            **spans_payload([Span("memory_item", _item_locator(stored.thread_id, stored.item_id), "confirmed")]),
        }).to_dict()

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

        items, replaced = self._of_thread(payload, thread_id)
        spans = [Span("memory_item", _item_locator(thread_id, i.item_id), "read") for i in items]
        return BlockResult.ok(
            data={
                "items": [i.to_dict() for i in items],
                "durable": self._durable,
                **replaced,
                "citable_figures": [i.item_id for i in items if i.is_figure and not i.uncitable],
                "uncitable_figures": [i.item_id for i in items if i.is_figure and i.uncitable],
                **spans_payload(spans),
            },
        ).to_dict()

    def _of_thread(self, payload: Dict[str, Any], thread_id: str) -> Tuple[List[MemoryItem], Dict[str, int]]:
        """The items that stand now; with ``history: true`` also those that later ones took the place of. Left out, they are counted."""
        items = self._select("thread_id=?", thread_id)
        if payload.get("history") is True:
            return items, {}
        now = [i for i in items if i.replaced_by is None]
        return now, {"replaced_not_shown": len(items) - len(now)} if len(now) < len(items) else {}

    # -- list ---------------------------------------------------------------

    def _list(self, payload: Dict[str, Any]) -> Dict:
        thread_id = str(payload.get("thread_id") or "").strip()
        if not thread_id:
            return BlockResult.failed("list needs a thread_id", data=spans_payload([])).to_dict()
        items, replaced = self._of_thread(payload, thread_id)
        spans = [Span("memory_item", _item_locator(thread_id, i.item_id)) for i in items]
        return BlockResult.ok(
            data={
                "thread_id": thread_id,
                "count": len(items),
                "tainted_count": sum(1 for i in items if i.tainted),
                "items": [i.summary() for i in items],
                **replaced,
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
        with self._at_once():
            gone, proposals = (self._db.execute(
                "DELETE FROM %s WHERE thread_id=? AND (? IS NULL OR retention_rule=?)" % table, (thread_id, rule, rule)
            ).rowcount for table in ("memory_thread_items", "memory_thread_proposals"))
        return BlockResult.ok(data={"thread_id": thread_id, "forgotten": gone, "proposals_forgotten": proposals, **spans_payload([])}).to_dict()

    # -- health -------------------------------------------------------------

    def _health(self) -> Dict:
        everything = self._select()
        total = len(everything)
        with self._at_once():
            self._end_those_out_of_time()
            waiting = self._db.execute("SELECT COUNT(*) FROM memory_thread_proposals WHERE state='pending'").fetchone()[0]
        return BlockResult.ok(
            data={
                "threads": len({i.thread_id for i in everything}),
                "durable": self._durable,
                "items": total,
                "proposals_pending": waiting,
                "tainted_items": sum(1 for i in everything if i.tainted),
                "uncitable_figures": sum(1 for i in everything if i.is_figure and i.uncitable),
                **spans_payload([]),
            },
        ).to_dict()
