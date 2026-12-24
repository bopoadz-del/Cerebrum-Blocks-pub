"""Budgets and forecasts, line by line, kept in versions.

A budget is a set of lines, each an amount for an account or cost code and, where they are said, a unit, a project and a period, always
with its currency. It is a draft until somebody else has approved it: the approval is a record, with who, when and of what, from the
block ``governance_gate`` or handed over by the program beside the input. Then it is locked and never changes; a change makes the next
version, which names the one it replaces and takes its place once it is approved as well. Amounts are exact decimals, and two currencies
are never added.

The block computes and keeps. What a difference means, and whether to approve, is somebody else's to say.
"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from typing import Any, Dict, List, Optional, Tuple

from app.core.asked import asked, only, rows, same, text
from app.core.http_errors import error_kind
from app.core.money_steps import decimals
from app.core.product_says import number
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

KINDS = ("budget", "forecast")
#: What makes a line the one it is. The currency is always among them.
KEY_FIELDS = ("code", "unit", "project", "period", "currency")
LINE_FIELDS = (*KEY_FIELDS, "amount", "note")
#: What is held against a budget.
SPENT_FIELDS = ("commitments", "actuals")
APPROVAL_PARTS = ("approved_by", "approved_at", "target_id", "approval_id", "note")
#: Under this name an approval is asked of governance_gate.
ACTION_TYPE = "budget_lock"
DIGITS = 60  # of a sum: the reckoning itself never rounds

Line = Dict[str, Any]
Key = Tuple[Optional[str], ...]


def _amount(value: Any, name: str) -> Decimal:
    found = number(value, name)
    if found.as_tuple().exponent < -8 or found.adjusted() > 17:
        raise ValueError(f"{name}: more than 18 digits before the point, or 8 after it, is no amount of money")
    return found


def _plain(value: Decimal) -> str:
    return format(value, "f")


def _currency(value: Any, name: str) -> str:
    found = text(value, name).upper()
    if not (len(found) == 3 and found.isascii() and found.isalpha()):
        raise ValueError(f"{name} must be a currency's three letters, not {found[:20]!r}")
    return found


def _count(value: Any, name: str) -> int:
    """A version or a revision; a form sends it as text."""
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip()[:9])
    if type(value) is not int:
        raise ValueError(f"{name} must be a whole number, not {str(value)[:20]!r}")
    return value


def _note(value: Any, name: str = "note") -> Dict[str, str]:
    return {} if value is None else {"note": text(value, name, 2000, lines=True)}


def _sum(values: List[Decimal]) -> Decimal:
    with localcontext() as exact:
        exact.prec = DIGITS
        return sum(values, Decimal(0))


def _less(whole: Decimal, *parts: Decimal) -> Decimal:
    return _sum([whole, *(part.copy_negate() for part in parts)])


def _line(row: Dict[str, Any], where: str, currency: Any, amount: bool = True) -> Line:
    only(row, LINE_FIELDS if amount else KEY_FIELDS, where)
    line: Line = {"code": text(row.get("code"), f"{where}: code (the account or cost code)")}
    for name in ("unit", "project", "period"):
        line[name] = None if row.get(name) is None else text(row[name], f"{where}: {name}")
    line["currency"] = _currency(row.get("currency") or currency, f"{where}: currency")
    if amount:
        line["amount"] = _plain(_amount(row.get("amount"), f"{where}: amount"))
        line.update(_note(row.get("note"), f"{where}: note"))
    return line


def _key(line: Line, names: Tuple[str, ...] = KEY_FIELDS) -> Key:
    return tuple(line[name] for name in names)


def _shown(line: Line) -> str:
    return ", ".join(f"{name} {line[name]}" for name in KEY_FIELDS if line[name] is not None)


def _lines(value: Any, name: str, currency: Any) -> List[Line]:
    """The lines of a budget. Two for one and the same thing are refused: nobody could say which of them holds."""
    found: List[Line] = []
    first: Dict[Key, int] = {}
    for at, row in enumerate(rows(value, name), 1):
        line = _line(row, f"{name}, line {at}", currency)
        if _key(line) in first:
            raise ValueError(f"{name}, lines {first[_key(line)]} and {at} are both for {_shown(line)}: make them one")
        first[_key(line)] = at
        found.append(line)
    return found


def _totals(lines: List[Line]) -> Dict[str, str]:
    by: Dict[str, List[Decimal]] = {}
    for line in lines:
        by.setdefault(line["currency"], []).append(Decimal(line["amount"]))
    return {currency: _plain(_sum(by[currency])) for currency in sorted(by)}


def _changes(before: List[Line], after: List[Line]) -> Dict[str, List[Line]]:
    old, new = {_key(line): line for line in before}, {_key(line): line for line in after}
    return {
        "added": [line for key, line in new.items() if key not in old],
        "removed": [line for key, line in old.items() if key not in new],
        "changed": [{**{name: line[name] for name in KEY_FIELDS}, "from": old[key]["amount"], "to": line["amount"],
                     "difference": _plain(_less(Decimal(line["amount"]), Decimal(old[key]["amount"])))}
                    for key, line in new.items() if key in old and Decimal(old[key]["amount"]) != Decimal(line["amount"])],
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _when(value: Any) -> str:
    """When an approval was given: a day, or a day and a time. Not one still to come, in any time zone."""
    said = text(value, "approval: approved_at (when)")
    try:
        found = datetime.fromisoformat(said)
    except ValueError:
        raise ValueError(f"approval: approved_at must be a day or a time, as 2026-01-31 or 2026-01-31T10:00:00+00:00, not {said[:40]!r}") from None
    if found.replace(tzinfo=found.tzinfo or timezone.utc) > datetime.now(timezone.utc) + timedelta(hours=14):
        raise ValueError(f"approval: approved_at {said} is still to come")
    return said


class BudgetControlBlock(UniversalBlock):
    """Budgets and forecasts in lines and versions, locked by a recorded approval."""

    name = "budget_control"
    version = "1.0.0"
    description = (
        "Budgets and forecasts in lines, each an exact amount by account or cost code, unit, project, period and currency, kept per customer in a "
        "file under DATA_DIR (in memory only without one). A draft is locked only by a recorded approval: one that the block governance_gate holds, or "
        "a record with who, when and of what that the program hands over beside the input; approved=true is none, and nobody who drafted it can "
        "approve it. A locked version never changes: a change makes the next one, which names the one it replaces, and one version is current. Also "
        "shows budget, commitments, actuals and what is left line by line, with every row that no line holds, and splits a total by given shares "
        "or equally so that the parts add up to it exactly. Currencies are never added or converted. Who acts is as the call says it: the program "
        "names them beside the input, from its own sign-in."
    )
    layer = 3
    tags = ["finance", "budget", "forecast", "cost_control", "approval"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    keeps = ("_budgets",)
    server_words = ("tenant_id",)  # a word it does not know is refused, the server's too
    ACTIONS = ("create", "change", "lock", "discard", "get", "list", "position", "split")
    TAKES = {
        "create": ("kind", "budget_id", "name", "by", "currency", "lines", "note"),
        "change": ("budget_id", "revision", "name", "by", "currency", "lines", "set_lines", "remove_lines", "note"),
        "lock": ("budget_id", "version", "approval"),
        "discard": ("budget_id", "version", "by", "note"),
        "get": ("budget_id", "version"),
        "list": ("kind",),
        "position": ("budget_id", "version", "currency", "commitments", "actuals", "match_on"),
        "split": ("total", "currency", "shares", "equal", "places"),
    }
    ui_schema = {
        "input": {"type": "json", "multiline": True,
                  "placeholder": '{"action": "create", "by": "who drafts it", "lines": [{"code": "C-100", "period": "2027-01", "currency": "EUR", "amount": "1000.00"}]}'},
        "output": {"type": "json"},
        "quick_actions": [],
        "input_fields": [
            {"name": "tenant_id", "type": "string", "description": "The customer whose budgets these are; the program says it beside the input"},
            {"name": "budget_id", "type": "string", "description": "The budget; the block gives one when a new budget names none"},
            {"name": "version", "type": "number", "description": "Which version; the current one when none is said, for lock and discard the draft"},
            {"name": "revision", "type": "number", "actions": ["change"], "description": "The revision you read; when another change came between, yours is refused"},
            {"name": "kind", "type": "string", "options": list(KINDS), "actions": ["create", "list"], "description": "budget (when nothing is said) or forecast"},
            {"name": "name", "type": "string", "actions": ["create", "change"], "description": "What the budget is called"},
            {"name": "by", "type": "string", "required_for": ["create", "change", "discard"], "description": "Who does this"},
            {"name": "lines", "type": "array", "required_for": ["create"],
             "description": "All the lines: code, amount, currency and, where they are known, unit (department or company), project, period, note"},
            {"name": "set_lines", "type": "array", "actions": ["change"],
             "description": "Lines to add, or to put in the place of the one with the same code, unit, project, period and currency"},
            {"name": "remove_lines", "type": "array", "actions": ["change"], "description": "Lines to take out, by code, unit, project, period and currency"},
            {"name": "approval", "type": "json", "actions": ["lock"],
             "description": "Only beside the input: approved_by, approved_at and target_id (the approval_target the draft shows), when governance_gate does not hold the approval"},
            {"name": "commitments", "type": "array", "actions": ["position"], "description": "What is ordered and not yet in the actuals: rows like the lines"},
            {"name": "actuals", "type": "array", "actions": ["position"], "description": "What is booked: rows like the lines"},
            {"name": "match_on", "type": "array", "actions": ["position"],
             "description": "What rows and lines are brought together on, of code, unit, project, period; all of them when none is said. The currency always counts"},
            {"name": "total", "type": "string", "required_for": ["split"], "description": "The amount to split"},
            {"name": "currency", "type": "string", "description": "The currency of the total, or of rows that name none"},
            {"name": "shares", "type": "array", "actions": ["split"], "description": "Rows of name and share; the parts are in proportion to the shares"},
            {"name": "equal", "type": "array", "actions": ["split"], "description": "Names, for equal parts"},
            {"name": "places", "type": "number", "actions": ["split"], "description": "Digits after the point of each part; as many as the currency has, or the total where it has more, when none is said"},
            {"name": "note", "type": "string", "actions": ["create", "change", "discard"], "description": "Why; kept with the version"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        #: customer -> budget_id -> {"kind", "versions": [...]}
        self._budgets: Dict[str, Dict[str, Dict[str, Any]]] = {}

    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        try:
            if any(isinstance(words, dict) and "approved" in words for words in (input_data, params)):
                raise ValueError("approved says neither who, when nor of what, and locks nothing: get the approval from governance_gate, or hand over "
                                 "the record of it as approval beside the input, with approved_by, approved_at and target_id")
            action, said, beside = asked(input_data, params, self.TAKES, ("tenant_id",))
            if action == "split":
                return {"status": "success", "action": action, **self._split(said)}
            tenant = text(said.get("tenant_id"), "tenant_id (the customer whose budgets these are)")
            if action == "lock":
                answer = await self._lock(tenant, said, beside)
            else:
                answer = getattr(self, f"_{action}")(tenant, said)
            return {"status": "success", "action": action, **copy.deepcopy(answer)}
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}

    # -- finding ------------------------------------------------------------------------------------------------------------------

    def _of(self, tenant: str, said: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        """The customer's own budget. Another's is not found."""
        budget_id = text(said.get("budget_id"), "budget_id")
        budget = self._budgets.get(tenant, {}).get(budget_id)
        if budget is None:
            raise ValueError(f"there is no budget {budget_id!r} here")
        return budget_id, budget

    @staticmethod
    def _in(state: str, budget: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The one version in this state, if any: never more than one is locked, and never more than one a draft."""
        return next((version for version in budget["versions"] if version["state"] == state), None)

    def _named(self, budget_id: str, budget: Dict[str, Any], said: Dict[str, Any], otherwise: str) -> Optional[Dict[str, Any]]:
        if said.get("version") is None:
            return self._in(otherwise, budget)
        wanted = _count(said["version"], "version")
        if not 1 <= wanted <= len(budget["versions"]):
            raise ValueError(f"budget {budget_id!r} has no version {wanted}; it has 1 to {len(budget['versions'])}")
        return budget["versions"][wanted - 1]

    @staticmethod
    def _target(tenant: str, budget_id: str, version: Dict[str, Any]) -> str:
        """What is approved: this version with these very lines. Changed by so much as one figure, it is another."""
        body = json.dumps([tenant, budget_id, version["version"], version["name"], version["lines"]], ensure_ascii=False, sort_keys=True)
        return f"{budget_id}/v{version['version']}#{hashlib.sha256(body.encode('utf-8')).hexdigest()[:16]}"

    def _public(self, tenant: str, budget_id: str, budget: Dict[str, Any], version: Dict[str, Any], whole: bool = True) -> Dict[str, Any]:
        shown = {"budget_id": budget_id, "kind": budget["kind"], **{k: v for k, v in version.items() if whole or k not in ("lines", "history")},
                 "line_count": len(version["lines"]), "totals": _totals(version["lines"]), "current": version["state"] == "locked"}
        if version["state"] == "draft":
            shown["approval_target"] = self._target(tenant, budget_id, version)
        return shown

    # -- making and changing ------------------------------------------------------------------------------------------------------

    @staticmethod
    def _kind(value: Any) -> str:
        kind = str(value).strip().lower()
        if kind not in KINDS:
            raise ValueError(f"kind is one of {', '.join(KINDS)}")
        return kind

    @staticmethod
    def _new(count: int, replaces: Optional[int], name: Optional[str], lines: List[Line], by: str, note: Any, revision: int = 1) -> Dict[str, Any]:
        """The revisions of a budget count on from version to version, so that one that was read never stands for two contents."""
        return {"version": count, "state": "draft", "revision": revision, "replaces": replaces, "replaced_by": None, "name": name, "lines": lines,
                "approval": None, "history": [{"at": _now(), "by": by, "did": "drafted", **_note(note)}]}

    def _create(self, tenant: str, said: Dict[str, Any]) -> Dict[str, Any]:
        kind = self._kind("budget" if said.get("kind") is None else said["kind"])
        by = text(said.get("by"), "by (who drafts it)")
        lines = _lines(said.get("lines"), "lines", said.get("currency"))
        name = None if said.get("name") is None else text(said["name"], "name")
        mine = self._budgets.get(tenant, {})
        if said.get("budget_id") is None:
            budget_id = next(free for n in range(1, len(mine) + 2) if (free := f"{kind}-{n}") not in mine)
        else:
            budget_id = text(said["budget_id"], "budget_id")
            if budget_id in mine:
                raise ValueError(f"there is a budget {budget_id!r} already; change it, or give another budget_id")
        budget = {"kind": kind, "versions": [self._new(1, None, name, lines, by, said.get("note"))]}
        self._budgets.setdefault(tenant, {})[budget_id] = budget
        return {"budget": self._public(tenant, budget_id, budget, budget["versions"][0])}

    def _change(self, tenant: str, said: Dict[str, Any]) -> Dict[str, Any]:
        budget_id, budget = self._of(tenant, said)
        by = text(said.get("by"), "by (who changes it)")
        draft, locked = self._in("draft", budget), self._in("locked", budget)
        before = draft or locked or budget["versions"][-1]
        if said.get("revision") is not None and _count(said["revision"], "revision") != before["revision"]:
            raise ValueError(f"version {before['version']} stands at revision {before['revision']}, not {said['revision']}: it was changed since you read it")
        if said.get("lines") is not None and (said.get("set_lines") is not None or said.get("remove_lines") is not None):
            raise ValueError("lines are all the lines; with them, set_lines and remove_lines have no use")
        if all(said.get(name) is None for name in ("lines", "set_lines", "remove_lines", "name")):
            raise ValueError("nothing to change: give lines, set_lines, remove_lines or name")
        lines = copy.deepcopy(before["lines"]) if said.get("lines") is None else _lines(said["lines"], "lines", said.get("currency"))
        if said.get("remove_lines") is not None:
            for at, row in enumerate(rows(said["remove_lines"], "remove_lines"), 1):
                gone = _line(row, f"remove_lines, line {at}", said.get("currency"), amount=False)
                left = [line for line in lines if _key(line) != _key(gone)]
                if len(left) == len(lines):
                    raise ValueError(f"remove_lines, line {at}: the budget has no line for {_shown(gone)}")
                lines = left
        if said.get("set_lines") is not None:
            by_key = {_key(line): line for line in lines}
            by_key.update({_key(line): line for line in _lines(said["set_lines"], "set_lines", said.get("currency"))})
            lines = list(by_key.values())
        if not lines:
            raise ValueError("no line would be left")
        name = before["name"] if said.get("name") is None else text(said["name"], "name")
        if (name, lines) == (before["name"], before["lines"]):
            raise ValueError("nothing would change: the budget says this already")
        changes = _changes(before["lines"], lines)
        if draft is None:
            version = self._new(len(budget["versions"]) + 1, locked and locked["version"], name, lines, by, said.get("note"),
                                1 + max(version["revision"] for version in budget["versions"]))
            budget["versions"].append(version)
        else:
            version, event = draft, {"at": _now(), "by": by, "did": "changed", "changes": changes, **_note(said.get("note"))}
            version.update(lines=lines, name=name, revision=version["revision"] + 1)
            version["history"].append(event)
        return {"budget": self._public(tenant, budget_id, budget, version), "changes": changes, "compared_with_version": before["version"]}

    def _discard(self, tenant: str, said: Dict[str, Any]) -> Dict[str, Any]:
        budget_id, budget = self._of(tenant, said)
        event = {"at": _now(), "by": text(said.get("by"), "by (who discards it)"), "did": "discarded", **_note(said.get("note"))}
        version = self._to_draft(budget_id, budget, said)
        version["state"] = "discarded"
        version["history"].append(event)
        return {"budget": self._public(tenant, budget_id, budget, version)}

    def _to_draft(self, budget_id: str, budget: Dict[str, Any], said: Dict[str, Any]) -> Dict[str, Any]:
        version = self._named(budget_id, budget, said, "draft")
        if version is None:
            raise ValueError(f"budget {budget_id!r} has no draft")
        if version["state"] != "draft":
            raise ValueError(f"version {version['version']} of budget {budget_id!r} is {version['state']}, and no draft")
        return version

    # -- approval -----------------------------------------------------------------------------------------------------------------

    async def _lock(self, tenant: str, said: Dict[str, Any], beside: Dict[str, Any]) -> Dict[str, Any]:
        budget_id, budget = self._of(tenant, said)
        version = self._to_draft(budget_id, budget, said)
        target = self._target(tenant, budget_id, version)
        if beside.get("approval") is not None:
            approval = self._handed_over(beside["approval"], target)
        elif said.get("approval") is not None:
            raise ValueError("approval is the program's to hand over, beside the input; a request cannot approve")
        else:
            approval = await self._from_the_gate(tenant, target)
        if any(same(event["by"], approval["approved_by"]) for event in version["history"]):
            raise ValueError(f"{approval['approved_by']} worked on this version and cannot approve it; somebody else does")
        before = self._in("locked", budget)
        if before is not None:
            before["state"], before["replaced_by"] = "replaced", version["version"]
        version["state"], version["approval"] = "locked", approval
        version["history"].append({"at": _now(), "by": approval["approved_by"], "did": "approved, and so locked"})
        return {"budget": self._public(tenant, budget_id, budget, version)}

    @staticmethod
    def _handed_over(record: Any, target: str) -> Dict[str, Any]:
        if not isinstance(record, dict):
            raise ValueError(f"approval is a record with approved_by, approved_at and target_id ({target}), not {type(record).__name__}")
        only(record, APPROVAL_PARTS, "approval")
        approval = {"approved_by": text(record.get("approved_by"), "approval: approved_by (who)"), "approved_at": _when(record.get("approved_at")),
                    "target_id": text(record.get("target_id"), f"approval: target_id (of what; this draft is {target})", 400), "from": "the program"}
        if approval["target_id"] != target:
            raise ValueError(f"the approval is of {approval['target_id']}, and this draft is now {target}: what was approved is not what would be locked")
        if record.get("approval_id") is not None:
            approval["approval_id"] = text(record["approval_id"], "approval: approval_id")
        return {**approval, **_note(record.get("note"), "approval: note")}

    async def _from_the_gate(self, tenant: str, target: str) -> Dict[str, Any]:
        how = (f"have it approved in governance_gate (create_request with action_type {ACTION_TYPE!r} and target_id {target!r}, then approve, by somebody "
               "else), or hand over the record of the approval as approval beside the input")
        try:
            gate = self.resolve_block("governance_gate")
        except ImportError:  # away from the Store there is no list of blocks to find it in
            gate = None
        if gate is None:
            raise ValueError(f"no approval came with this call, and the block governance_gate is not here to be asked: {how}")
        answer = await gate.process({"action": "require_approved", "tenant_id": tenant, "action_type": ACTION_TYPE, "target_id": target}, {})
        request = (answer.get("result") or {}).get("request") if isinstance(answer, dict) and answer.get("status") == "ok" else None
        if not request or request.get("status") != "approved" or not request.get("approved_by") or not request.get("approved_at"):
            raise ValueError(f"this draft has no recorded approval: {how}")
        return {"approved_by": str(request["approved_by"]), "approved_at": datetime.fromtimestamp(float(request["approved_at"]), timezone.utc).isoformat(timespec="seconds"),
                "target_id": target, "from": "governance_gate"}

    # -- reading ------------------------------------------------------------------------------------------------------------------

    def _get(self, tenant: str, said: Dict[str, Any]) -> Dict[str, Any]:
        budget_id, budget = self._of(tenant, said)
        version = self._named(budget_id, budget, said, "locked") or self._in("draft", budget) or budget["versions"][-1]
        return {"budget": self._public(tenant, budget_id, budget, version),
                "versions": [{name: v[name] for name in ("version", "state", "replaces", "replaced_by", "revision")} for v in budget["versions"]]}

    def _list(self, tenant: str, said: Dict[str, Any]) -> Dict[str, Any]:
        kinds = KINDS if said.get("kind") is None else (self._kind(said["kind"]),)
        found = [{"budget_id": budget_id, "kind": budget["kind"],
                  "versions": [self._public(tenant, budget_id, budget, version, whole=False) for version in budget["versions"]]}
                 for budget_id, budget in self._budgets.get(tenant, {}).items() if budget["kind"] in kinds]
        return {"budgets": found, "count": len(found)}

    def _position(self, tenant: str, said: Dict[str, Any]) -> Dict[str, Any]:
        budget_id, budget = self._of(tenant, said)
        version = self._named(budget_id, budget, said, "locked")
        if version is None:
            raise ValueError(f"budget {budget_id!r} has no locked version; name the version to look at a draft")
        on = KEY_FIELDS if said.get("match_on") is None else said["match_on"]
        if not isinstance(on, (list, tuple)) or not on or any(name not in KEY_FIELDS for name in on):
            raise ValueError(f"match_on is a list of names out of {', '.join(KEY_FIELDS)}")
        names = tuple(name for name in KEY_FIELDS if name in on or name == "currency")
        given = [name for name in SPENT_FIELDS if said.get(name) is not None]
        if not given:
            raise ValueError("position needs commitments, actuals or both, to hold against the budget")
        groups: Dict[Key, Dict[str, List[Decimal]]] = {}
        for line in version["lines"]:
            groups.setdefault(_key(line, names), {}).setdefault("budget", []).append(Decimal(line["amount"]))
        for name in given:
            for at, row in enumerate(rows(said[name], name, least=0), 1):
                line = _line(row, f"{name}, row {at}", said.get("currency"))
                groups.setdefault(_key(line, names), {}).setdefault(name, []).append(Decimal(line["amount"]))
        inside, outside = [], []
        for key, group in groups.items():
            sums = {name: _sum(group.get(name, [])) for name in ("budget", *given)}
            row = {**dict(zip(names, key)), **{name: _plain(sums[name]) if name in given else None for name in SPENT_FIELDS},
                   "rows": {name: len(group.get(name, [])) for name in given}}
            if "budget" in group:
                inside.append({**row, "budget": _plain(sums["budget"]), "left": _plain(_less(sums["budget"], *(sums[name] for name in given)))})
            else:
                outside.append(row)
        totals = {}
        for currency in sorted({row["currency"] for row in (*inside, *outside)}):
            here, there = ([row for row in part if row["currency"] == currency] for part in (inside, outside))
            total = {"budget": _plain(_sum([Decimal(row["budget"]) for row in here]))}
            for name in given:
                total[name] = _plain(_sum([Decimal(row[name]) for row in (*here, *there)]))
                total[f"{name}_not_in_budget"] = _plain(_sum([Decimal(row[name]) for row in there]))
            total["left"] = _plain(_less(Decimal(total["budget"]), *(Decimal(total[name]) for name in given)))
            totals[currency] = total
        return {"budget_id": budget_id, "kind": budget["kind"], "version": version["version"], "state": version["state"], "matched_on": list(names),
                "lines": inside, "not_in_budget": outside, "totals": totals, "not_given": [name for name in SPENT_FIELDS if name not in given],
                "left_is": f"budget less {' and '.join(given)}. Commitments are taken as ordered and not yet in the actuals. The totals also hold the rows that no line is for"}

    # -- splitting ----------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _split(said: Dict[str, Any]) -> Dict[str, Any]:
        """Parts in proportion to the shares, cut to the places; what the cutting leaves over goes, one smallest unit each, to where most
        was cut off. So they add up to the total, whatever the shares."""
        total, currency = _amount(said.get("total"), "total"), _currency(said.get("currency"), "currency")
        if (said.get("shares") is None) == (said.get("equal") is None):
            raise ValueError("give shares (rows of name and share) or equal (names), one of the two")
        if said.get("equal") is not None:
            if not isinstance(said["equal"], (list, tuple)) or not said["equal"]:
                raise ValueError("equal must be a list of names")
            parts = [(text(name, f"equal, number {at}"), Decimal(1)) for at, name in enumerate(said["equal"], 1)]
        else:
            parts = []
            for at, row in enumerate(rows(said["shares"], "shares"), 1):
                only(row, ("name", "share"), f"shares, row {at}")
                parts.append((text(row.get("name"), f"shares, row {at}: name"), _amount(row.get("share"), f"shares, row {at}: share")))
                if parts[-1][1] < 0:
                    raise ValueError(f"shares, row {at}: a share is not below zero")
        names = [name for name, _ in parts]
        if len(set(names)) < len(names):
            raise ValueError(f"{', '.join(sorted({name for name in names if names.count(name) > 1}))}: named more than once")
        whole = _sum([share for _, share in parts])
        if not whole:
            raise ValueError("every share is zero; there is no proportion to split by")
        own = max(0, -total.normalize().as_tuple().exponent)
        places = max(decimals(currency), own) if said.get("places") is None else _count(said["places"], "places")
        if not 0 <= places <= 8:
            raise ValueError("places is a whole number from 0 to 8")
        if own > places:
            raise ValueError(f"the total {_plain(total)} has {own} digits after the point; parts with {places} cannot add up to it")
        units, weights = int(abs(total).scaleb(places)), [int(share.scaleb(8)) for _, share in parts]
        cut = [divmod(units * weight, sum(weights)) for weight in weights]
        over = units - sum(part for part, _ in cut)
        up = sorted(sorted(range(len(parts)), key=lambda at: -cut[at][1])[:over])
        amounts = [Decimal((-1 if total < 0 else 1) * (cut[at][0] + (at in up))).scaleb(-places) for at in range(len(parts))]
        return {"total": _plain(total), "currency": currency, "places": places, "shares_total": _plain(whole),
                "parts": [{"name": name, "share": _plain(share), "amount": _plain(amount)} for (name, share), amount in zip(parts, amounts)],
                "got_the_rounding": [names[at] for at in up], "sum_of_parts": _plain(_sum(amounts))}
