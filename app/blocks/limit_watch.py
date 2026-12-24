"""Limit watch: a person saves a limit on a figure and is told once when the figure gets there.

A limit is a subject, ``above`` or ``below``, a figure with its unit, and how old a figure may be to count. The program supplies
the figures (``readings``) with every ``check``; the block has no clock that starts a check and fetches nothing. A figure counts
only when it is of the same subject and in the same unit, and has a time no further from now than the limit allows. One that is
missing, stale or no number never counts as reached, and the answer names each limit that could not be looked at and why.

The message goes through the block ``notification``. Before it is sent the limit is marked ``sending`` in the file; it is closed
only when notification says the message was sent. Where nothing was sent it waits again, and the next check that finds it reached
tries again. If the program stops in between, or the answer does not say, the limit stays ``sending``: the message may be out, so
no check sends it a second time. Somebody looks, and ``settle`` says which it was. The message carries an ``alarm_id`` that stays the
same over every try, so that a receiver can tell a repeat.

Limits are kept in a file under DATA_DIR (or ``store_path``), which is not held while a message is on its way.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from app.core.http_errors import error_kind
from app.core.kept import kept
from app.core.one_call import NotOneCall
from app.core.product_says import number, terms
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

WHEN = {"above": "at or above", "below": "at or below"}
#: The channels of the notification block that reach somebody. (Its ``mcp`` calls another block and is not for this.)
CHANNELS = ("email", "smtp", "webhook", "slack")
STATES = ("waiting", "sending", "told", "cancelled")
IN_MEMORY = "in memory only: gone when this program ends or the block is made anew; name a file with store_path or DATA_DIR"

Record = Dict[str, Any]


def _now() -> float:
    return time.time()


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def _figure_of(value: Any, name: str) -> Decimal:
    found = number(value, name)
    if found and not (found.adjusted() < 30 and found.as_tuple().exponent > -30):
        raise ValueError(f"{name}: {str(value)[:40]} is no figure that can be watched, with more than 30 digits before or after the point")
    return found


def _plain(value: Decimal) -> str:
    return format(value, "f")


def _text(value: Any, name: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"{name} is required, as text" if value is None else f"{name} must be a text, not {type(value).__name__}")
    if not str(value).strip():
        raise ValueError(f"{name} is required, as text")
    return str(value).strip()


def _when_read(value: Any) -> float:
    """The time of a reading: with its time zone, or seconds since 1970."""
    if value is None or value == "":
        raise ValueError("it came without a time, so nobody can say how old it is")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(number(value, "at"))
    try:
        found = datetime.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError(f"its time {str(value)[:40]!r} is none") from None
    if found.tzinfo is None:
        raise ValueError(f"its time {str(value)[:40]!r} has no time zone")
    return found.timestamp()


class _Limits:
    """The saved limits. Their file is held only while they are read or written, never while a message is on its way."""

    name = "limit_watch"
    keeps = ("limits",)

    def __init__(self, config: Any):
        self.config = config
        self.limits: Dict[str, Record] = {}


class LimitWatchBlock(UniversalBlock):
    """Limits people save on the program's figures, each told once."""

    name = "limit_watch"
    version = "1.0.0"
    description = (
        "A person saves a limit on a figure (subject, above or below, figure with unit, how old a figure may be) and is told once, through the "
        "notification block, when the figure is at it or past it. The program supplies the figures with every check and starts the checks; the block "
        "fetches nothing and has no clock of its own. A figure that is missing, stale, in another unit or no number never counts as reached and is "
        "named. A limit is closed only when the message was really sent; if the program stops in between it is not sent twice but shown as unsure. "
        "Kept in a file under DATA_DIR (in memory only without one)."
    )
    layer = 3
    tags = ["monitoring", "alert", "threshold", "notification"]
    requires = ["notification"]
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    one_call = True
    ACTIONS = ("add", "list", "cancel", "check", "settle")

    ui_schema = {
        "input": {"type": "json", "multiline": True, "placeholder": (
            '{"action": "add", "person_id": "p1", "subject": "cold room 2", "when": "above", "limit": 8, "unit": "°C", '
            '"max_age_seconds": 900, "channel": "email", "to": "p1@example.com"}')},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
        "input_fields": [
            {"name": "person_id", "type": "string", "label": "Whose limit it is; the program says it from its sign-in", "required_for": ["add", "list", "cancel"]},
            {"name": "tenant_id", "type": "string", "label": "The customer; limits and figures of one never meet those of another"},
            {"name": "subject", "type": "string", "label": "What the figure is of, written exactly as the readings name it", "required_for": ["add"]},
            {"name": "when", "type": "string", "label": "above: told at the limit or above it; below: at it or below it", "options": list(WHEN), "required_for": ["add"]},
            {"name": "limit", "type": "number", "label": "The figure", "required_for": ["add"]},
            {"name": "unit", "type": "string", "label": "Its unit, written exactly as in the readings; nothing is converted", "required_for": ["add"]},
            {"name": "max_age_seconds", "type": "number", "label": "How old a figure may be to count; the person's or the product's to say, there is no default",
             "required_for": ["add"]},
            {"name": "channel", "type": "string", "label": "How the person is told", "options": list(CHANNELS), "required_for": ["add"]},
            {"name": "to", "type": "string", "label": "One address: needed for email and smtp; for webhook a URL, else the product's own; not for slack", "actions": ["add"]},
            {"name": "message", "type": "string", "label": "Words of the person's own, put before the line with the figures", "actions": ["add"]},
            {"name": "limit_id", "type": "string", "label": "Which limit", "required_for": ["cancel", "settle"]},
            {"name": "state", "type": "string", "label": "Only limits in this state", "options": list(STATES), "actions": ["list"]},
            {"name": "readings", "type": "array", "label": "Only beside the input: rows of subject, value, unit, at (a time with its zone) and source",
             "required_for": ["check"]},
            {"name": "was_sent", "type": "boolean", "label": "Of a limit that is unsure: true closes it, false lets it wait again", "required_for": ["settle"]},
        ],
    }

    def __init__(self, hal_block: Any = None, config: Optional[Dict[str, Any]] = None):
        super().__init__(hal_block, config)
        self._store = _Limits(self.config)

    def _one_call(self, input_data: Any, params: Any) -> Tuple[Any, Any]:
        """The figures are the program's: the input may be what a model wrote."""
        if isinstance(input_data, dict) and input_data.get("readings") is not None and not (isinstance(params, dict) and params.get("readings") is not None):
            raise NotOneCall("readings are the program's to say, beside the input")
        return super()._one_call({} if input_data is None else input_data, params)

    @only_what_is_said(keep=("readings",))
    async def process(self, input_data: Any, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        said = input_data
        action = said.get("action")
        does = {"add": self._add, "list": self._list, "cancel": self._cancel, "check": self._check, "settle": self._settle}.get(action)
        if does is None:
            return {"status": "error", "error": f"action must be one of {', '.join(self.ACTIONS)}, not {str(action)[:40]!r}"}
        try:
            return await does({**said, "tenant_id": "" if said.get("tenant_id") is None else _text(said["tenant_id"], "tenant_id")})
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "action": action}

    # -- the limits ----------------------------------------------------------

    @staticmethod
    def _shown(record: Record, in_a_file: Optional[bool] = None) -> Record:
        out = {k: v for k, v in record.items() if k != "tenant_id" and v is not None}
        return out if in_a_file is None else {"status": "success", "limit": out, "limits_kept": "in a file" if in_a_file else IN_MEMORY}

    async def _add(self, said: Dict[str, Any]) -> Dict[str, Any]:
        when = said.get("when")
        if when not in WHEN:
            raise ValueError("when must be above or below")
        if said.get("limit") is None:
            raise ValueError("limit is required: the figure at which the person is to be told")
        limit = _figure_of(said["limit"], "limit")
        age = terms(said, None, self.config, ("max_age_seconds",)).get("max_age_seconds")
        if age is None:
            raise ValueError("max_age_seconds is required: how old a figure may be to count. There is no default")
        if _figure_of(age, "max_age_seconds") <= 0:
            raise ValueError("max_age_seconds must be more than 0")
        channel = said.get("channel")
        if channel not in CHANNELS:
            raise ValueError(f"channel must be one of {', '.join(CHANNELS)}")
        to = said.get("to")
        if to is not None and (not isinstance(to, str) or "," in to):
            raise ValueError("to must be one address: a limit tells one person")
        if to is None and channel in ("email", "smtp"):
            raise ValueError(f"to is required for {channel}: the address of the person")
        if to is not None and channel == "slack":
            raise ValueError("slack goes to the product's one address; leave to out, or choose another channel")
        if channel == "webhook" and to is not None and not to.strip().startswith(("http://", "https://")):
            raise ValueError("to must be a web address for webhook")
        if said.get("message") is not None and not isinstance(said["message"], str):
            raise ValueError("message must be a text")
        record: Record = {
            "limit_id": uuid.uuid4().hex, "tenant_id": said["tenant_id"], "person_id": _text(said.get("person_id"), "person_id"),
            "subject": _text(said.get("subject"), "subject"), "when": when, "limit": _plain(limit), "unit": _text(said.get("unit"), "unit"),
            "max_age_seconds": _plain(number(age, "max_age_seconds")), "channel": channel, "to": None if to is None else to.strip(),
            "message": said.get("message"), "state": "waiting", "created_at": _iso(_now()),
        }
        what = [name for name in record if name not in ("limit_id", "state", "created_at", "limit")]
        async with kept(self._store) as in_a_file:
            for there in self._store.limits.values():
                if there["state"] in ("waiting", "sending") and all(there[n] == record[n] for n in what) and Decimal(there["limit"]) == limit:
                    return {**self._shown(there, in_a_file), "already_saved": True}
            self._store.limits[record["limit_id"]] = record
            return self._shown(record, in_a_file)

    async def _list(self, said: Dict[str, Any]) -> Dict[str, Any]:
        person, state = _text(said.get("person_id"), "person_id"), said.get("state")
        if state is not None and state not in STATES:
            raise ValueError(f"state must be one of {', '.join(STATES)}")
        async with kept(self._store) as in_a_file:
            found = [self._shown(r) for r in self._store.limits.values()
                     if (r["tenant_id"], r["person_id"]) == (said["tenant_id"], person) and state in (None, r["state"])]
        return {"status": "success", "limits": found, "count": len(found), "limits_kept": "in a file" if in_a_file else IN_MEMORY}

    def _one(self, said: Dict[str, Any]) -> Record:
        """The limit of the call. One of another customer or person is answered as one that is not there."""
        limit_id = _text(said.get("limit_id"), "limit_id")
        found = self._store.limits.get(limit_id)
        if found is None or found["tenant_id"] != said["tenant_id"] or said.get("person_id") is not None and _text(said["person_id"], "person_id") != found["person_id"]:
            raise ValueError(f"there is no limit {limit_id[:60]!r} here")
        return found

    async def _cancel(self, said: Dict[str, Any]) -> Dict[str, Any]:
        _text(said.get("person_id"), "person_id")
        async with kept(self._store) as in_a_file:
            record = self._one(said)
            if record["state"] != "waiting":
                raise ValueError(f"the limit is {record['state']}; only one that waits can be cancelled"
                                 + (". Its message may be out: settle it" if record["state"] == "sending" else ""))
            record.update(state="cancelled", cancelled_at=_iso(_now()))
            return self._shown(record, in_a_file)

    async def _settle(self, said: Dict[str, Any]) -> Dict[str, Any]:
        """Somebody looked whether the message had gone out."""
        was_sent = said.get("was_sent")
        if not isinstance(was_sent, bool):
            raise ValueError("was_sent is required: true or false")
        async with kept(self._store) as in_a_file:
            record = self._one(said)
            if record["state"] != "sending":
                raise ValueError(f"the limit is {record['state']}; only one whose message may be out is settled")
            self._close(record, was_sent, None, "somebody looked: it had not been sent")
            return self._shown(record, in_a_file)

    @staticmethod
    def _close(record: Record, was_sent: bool, message_id: Any, why: str) -> None:
        record.pop("sending_since", None)
        if was_sent:
            record.pop("last_failure", None)
            record.update(state="told", told_at=_iso(_now()), **({"message_id": str(message_id)} if message_id else {}))
        else:
            record.pop("reading", None)
            record.update(state="waiting", last_failure={"at": _iso(_now()), "why": why})

    # -- the check -----------------------------------------------------------

    @staticmethod
    def _by_subject(rows: Any) -> Tuple[Dict[str, List[Record]], List[Record]]:
        """The figures by subject, and every row that is none."""
        if not isinstance(rows, (list, tuple)):
            raise ValueError("readings are required beside the input: a list of rows of subject, value, unit, at and source")
        found: Dict[str, List[Record]] = {}
        left_out: List[Record] = []
        for at, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                left_out.append({"row": at, "why": f"it is no row of named fields but {type(row).__name__}"})
                continue
            try:
                subject = _text(row.get("subject"), "subject")
            except ValueError as exc:
                left_out.append({"row": at, "why": str(exc)})
                continue
            found.setdefault(subject, []).append({**row, "row": at})
        return found, left_out

    @staticmethod
    def _figure(limit: Record, rows: List[Record], now: float) -> Record:
        """The newest figure that counts for this limit. ValueError says why there is none."""
        if not rows:
            raise ValueError("no figure came for this subject")
        good: List[Tuple[float, Decimal, Record]] = []
        why: List[str] = []
        for row in rows:
            try:
                if row.get("value") is None or row.get("value") == "":
                    raise ValueError("it came without a value")
                value = _figure_of(row["value"], "its value")
                unit = row.get("unit")
                if not isinstance(unit, str) or not unit.strip():
                    raise ValueError("it came without a unit")
                if unit.strip() != limit["unit"]:
                    raise ValueError(f"it is in {unit.strip()[:40]!r} and the limit in {limit['unit']!r}; nothing is converted")
                at = _when_read(row.get("at"))
                if abs(now - at) > float(limit["max_age_seconds"]):
                    raise ValueError(f"it is of {_iso(at)}, {'older' if at < now else 'further ahead'} than the {limit['max_age_seconds']} seconds that count")
            except (ValueError, OverflowError, OSError) as exc:
                why.append(f"row {row['row']}: {exc}")
                continue
            good.append((at, value, row))
        if not good:
            raise ValueError("; ".join(why))
        newest = max(at for at, _, _ in good)
        last = [(value, row) for at, value, row in good if at == newest]
        if len({value for value, _ in last}) > 1:
            raise ValueError(f"rows {', '.join(str(row['row']) for _, row in last)} give different figures for the same moment")
        value, row = last[0]
        return {"value": _plain(value), "unit": limit["unit"], "at": _iso(newest), **({"source": str(row["source"])[:200]} if row.get("source") else {})}

    async def _check(self, said: Dict[str, Any]) -> Dict[str, Any]:
        rows, left_out = self._by_subject(said.get("readings"))
        out: Dict[str, List[Record]] = {"told": [], "not_reached": [], "not_compared": [], "not_sent": [], "unsure": []}
        reached: List[Tuple[str, Record]] = []
        async with kept(self._store) as in_a_file:
            now = _now()
            for limit in self._store.limits.values():
                if limit["tenant_id"] != said["tenant_id"] or limit["state"] not in ("waiting", "sending"):
                    continue
                about = {"limit_id": limit["limit_id"], "person_id": limit["person_id"], "subject": limit["subject"]}
                if limit["state"] == "sending":
                    out["unsure"].append(self._unsure(limit))
                    continue
                try:
                    figure = self._figure(limit, rows.get(limit["subject"], []), now)
                except ValueError as exc:
                    out["not_compared"].append({**about, "why": str(exc)})
                    continue
                value, bound = Decimal(figure["value"]), Decimal(limit["limit"])
                if value >= bound if limit["when"] == "above" else value <= bound:
                    reached.append((limit["limit_id"], figure))
                else:
                    out["not_reached"].append({**about, "reading": figure})
        for limit_id, figure in reached:
            await self._tell(limit_id, figure, out)
        done = {"status": "partial" if out["not_sent"] or out["unsure"] else "success", "checked": sum(map(len, out.values())), **out,
                "limits_kept": "in a file" if in_a_file else IN_MEMORY}
        return {**done, "readings_left_out": left_out} if left_out else done

    @staticmethod
    def _unsure(limit: Record) -> Record:
        return {"limit_id": limit["limit_id"], "person_id": limit["person_id"], "subject": limit["subject"], "sending_since": limit["sending_since"],
                "why": "its message was on its way when the program stopped or another call began it, and may be out: it is not sent again until settle says"}

    async def _tell(self, limit_id: str, figure: Record, out: Dict[str, List[Record]]) -> None:
        """Mark, send, close: three steps, so that a stop between any two of them never sends twice."""
        async with kept(self._store):
            limit = self._store.limits.get(limit_id)
            if limit is None or limit["state"] != "waiting":  # another call was first
                if limit is not None and limit["state"] == "sending":
                    out["unsure"].append(self._unsure(limit))
                return
            before = {k: limit[k] for k in ("limit_id", "person_id", "subject", "channel", "to")}
        notification, cannot = await self._notification(before["channel"], before["to"])
        async with kept(self._store):
            limit = self._store.limits[limit_id]
            if limit["state"] != "waiting":
                if limit["state"] == "sending":
                    out["unsure"].append(self._unsure(limit))
                return
            if cannot:
                limit["last_failure"] = {"at": _iso(_now()), "why": cannot}
            else:
                limit.setdefault("alarm_id", uuid.uuid4().hex)
                limit.update(state="sending", sending_since=_iso(_now()), reading=figure)
            mine = dict(limit)
        about = {**{k: before[k] for k in ("limit_id", "person_id", "subject")}, "reading": figure}
        if cannot:
            out["not_sent"].append({**about, "why": cannot})
            return
        answer = await notification.execute(self._message(mine), {"action": "send"})
        result = answer.get("result") if isinstance(answer, dict) and isinstance(answer.get("result"), dict) else {}
        sent = result.get("sent")
        why = str(result.get("error") or result.get("note") or "notification did not say why")[:500]
        async with kept(self._store):
            limit = self._store.limits[limit_id]
            if limit["state"] == "sending" and sent in (True, False):
                self._close(limit, sent, result.get("message_id"), why)
        if sent is True:
            out["told"].append({**about, "alarm_id": mine["alarm_id"], "channel": mine["channel"]})
        elif sent is False:
            out["not_sent"].append({**about, "why": why})
        else:
            out["unsure"].append({**self._unsure(mine), "why": f"notification did not say whether it was sent ({why}): it is not sent again until settle says"})

    async def _notification(self, channel: str, to: Optional[str]) -> Tuple[Any, str]:
        """The block that sends, or why it cannot. One that would only put the message in its outbox is not asked to:
        nothing sends an outbox later, and every check would put one more there."""
        try:
            block = self.resolve_block("notification")
        except ImportError:  # away from the Store there is no list of blocks to find it in
            block = None
        if block is None:
            return None, "the block notification is not here to send it"
        if channel == "smtp" or channel == "webhook" and to is None:
            answer = await block.execute({"action": "health"}, {})
            told = answer.get("result") if isinstance(answer, dict) else None
            if isinstance(told, dict) and (told.get("delivery") or {}).get(channel) == "outbox":
                return None, f"notification has no address or server set for {channel}, so nothing would leave"
        return block, ""

    @staticmethod
    def _message(limit: Record) -> Dict[str, Any]:
        figure = limit["reading"]
        line = (f"{limit['subject']}: {figure['value']} {figure['unit']}, {WHEN[limit['when']]} the limit of {limit['limit']} {limit['unit']} "
                f"({figure['at']}{', ' + figure['source'] if figure.get('source') else ''})")
        return {
            "channel": limit["channel"], **({"to": limit["to"]} if limit["to"] else {}),
            "subject": " ".join(f"{limit['subject']}: {figure['value']} {figure['unit']}".split()),
            "message": f"{limit['message']}\n{line}" if limit["message"] else line,
            "event": "limit_reached", "source": "limit_watch",
            "payload": {"alarm_id": limit["alarm_id"], "limit_id": limit["limit_id"], "person_id": limit["person_id"], "subject": limit["subject"],
                        "when": limit["when"], "limit": limit["limit"], "unit": limit["unit"], "reading": figure},
        }
