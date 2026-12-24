"""A tree of codes - accounts, cost codes, a work breakdown - checked, and kept in versions.

Each check has one right answer and is given as a fact with its own name: a parent that is not there, a loop, a code that stands twice, a
mapping from old to new whose days overlap or leave a gap. How much a fact matters is not said here, for it depends on what the tree is
used for. A tree that is none (a code twice, a parent missing, a loop) is not saved. A version is proposed by one person and approved by
another; one is active, and those before it stay as they were.
"""

from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from app.core.asked import asked, day, only, rows, same, text
from app.core.http_errors import error_kind
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

CODE_PARTS = ("code", "parent", "name", "active", "type", "normal_side", "note", "more")
MAPPING_PARTS = ("from", "to", "valid_from", "valid_to", "source_system", "status", "proposed_by", "approved_by", "note")
MAPPING_STATES = ("proposed", "approved", "rejected")
#: With one of these, the codes are no tree.
NO_TREE = ("duplicate_code", "parent_missing", "loop")
#: The days between which an old code has to have a mapping.
NEEDED_FIELDS = ("needed_from", "needed_to")
FIRST, LAST = date.min.isoformat(), date.max.isoformat()

Row = Dict[str, Any]
Tree = Dict[str, Row]


def _codes(value: Any, name: str) -> Tuple[List[Row], Tree]:
    """Every row as it is given, and the tree of them by code; of a code that stands twice, the first."""
    found: List[Row] = []
    tree: Tree = {}
    for at, row in enumerate(rows(value, name), 1):
        where = f"{name}, row {at}"
        only(row, CODE_PARTS, where)
        kept: Row = {"code": text(row.get("code"), f"{where}: code"), "parent": None if row.get("parent") is None else text(row["parent"], f"{where}: parent"),
                     "active": row.get("active", True)}
        if not isinstance(kept["active"], bool):
            raise ValueError(f"{where}: active is true or false")
        for part in ("name", "type", "normal_side", "note"):
            if row.get(part) is not None:
                kept[part] = text(row[part], f"{where}: {part}", 2000, lines=True)
        if row.get("more") is not None:
            if not isinstance(row["more"], Mapping):
                raise ValueError(f"{where}: more is an object with what else is to be kept with the code")
            kept["more"] = copy.deepcopy(dict(row["more"]))
        found.append(kept)
        tree.setdefault(kept["code"], kept)
    return found, tree


def _mappings(value: Any) -> List[Row]:
    found = []
    for at, row in enumerate(rows(value, "mappings", least=0), 1):
        where = f"mappings, row {at}"
        only(row, MAPPING_PARTS, where)
        kept: Row = {"number": at, "from": text(row.get("from"), f"{where}: from (the old code)"), "to": text(row.get("to"), f"{where}: to (the new code)"),
                     "status": str(row.get("status") or "proposed").strip().lower()}
        if kept["status"] not in MAPPING_STATES:
            raise ValueError(f"{where}: status is one of {', '.join(MAPPING_STATES)}")
        for part in ("valid_from", "valid_to"):
            kept[part] = None if row.get(part) is None else day(row[part], f"{where}: {part}")
        for part in ("source_system", "proposed_by", "approved_by"):
            kept[part] = None if row.get(part) is None else text(row[part], f"{where}: {part}")
        if row.get("note") is not None:
            kept["note"] = text(row["note"], f"{where}: note", 2000, lines=True)
        found.append(kept)
    return found


def _tree_facts(found: List[Row], tree: Tree) -> List[Row]:
    facts: List[Row] = []
    at: Dict[str, List[int]] = {}
    for number, row in enumerate(found, 1):
        at.setdefault(row["code"], []).append(number)
    facts += [{"fact": "duplicate_code", "code": code, "rows": numbers} for code, numbers in at.items() if len(numbers) > 1]
    for code, row in tree.items():
        if row["parent"] is not None and row["parent"] not in tree:
            facts.append({"fact": "parent_missing", "code": code, "parent": row["parent"]})
        elif row["parent"] is not None and row["active"] and not tree[row["parent"]]["active"]:
            facts.append({"fact": "parent_inactive", "code": code, "parent": row["parent"]})
    done: set = set()
    for code in tree:
        trail: Dict[str, int] = {}
        here: Optional[str] = code
        while here in tree and here not in done and here not in trail:
            trail[here] = len(trail)
            here = tree[here]["parent"]
        if here in trail:
            facts.append({"fact": "loop", "codes": [*list(trail)[trail[here]:], here]})
        done.update(trail)
    return facts


def _next(value: str, by: int) -> str:
    return (date.fromisoformat(value) + timedelta(days=by)).isoformat()


def _windows(numbered: List[Row]) -> List[Tuple[str, str, int]]:
    return sorted((row["valid_from"] or FIRST, row["valid_to"] or LAST, row["number"]) for row in numbered)


def _mapping_facts(mappings: List[Row], before: Optional[Tree], after: Tree, needed_from: Optional[str], needed_to: Optional[str]) -> List[Row]:
    """Both days of a mapping belong to it. One that was rejected counts for nothing."""
    facts: List[Row] = []
    by_code: Dict[Tuple[str, Optional[str]], List[Row]] = {}
    for row in (row for row in mappings if row["status"] != "rejected"):
        its = {"mapping": row["number"], "from": row["from"], "to": row["to"]}
        if before is not None and row["from"] not in before:
            facts.append({"fact": "mapping_from_unknown", **its})
        if row["to"] not in after:
            facts.append({"fact": "mapping_to_unknown", **its})
        elif not after[row["to"]]["active"]:
            facts.append({"fact": "mapping_to_inactive", **its})
        if row["status"] == "approved" and row["approved_by"] is None:
            facts.append({"fact": "mapping_approved_by_nobody", **its})
        if row["approved_by"] is not None and row["proposed_by"] is not None and same(row["approved_by"], row["proposed_by"]):
            facts.append({"fact": "mapping_approved_by_its_proposer", **its, "by": row["approved_by"]})
        if (row["valid_from"] or FIRST) > (row["valid_to"] or LAST):
            facts.append({"fact": "mapping_ends_before_it_begins", **its, "valid_from": row["valid_from"], "valid_to": row["valid_to"]})
        else:
            by_code.setdefault((row["from"], row["source_system"]), []).append(row)
    for (code, system), its_rows in by_code.items():
        its = {"from": code, "source_system": system}
        windows = _windows(its_rows)
        for at, (begins, ends, number) in enumerate(windows):
            for later, later_ends, other in windows[at + 1:]:
                if later > ends:
                    break
                facts.append({"fact": "mapping_overlap", **its, "mappings": [number, other], "first_day": later if later != FIRST else None,
                              "last_day": None if min(ends, later_ends) == LAST else min(ends, later_ends)})
        reached = _next(needed_from, -1) if needed_from is not None and needed_from > FIRST else None
        over = _next(needed_to, 1) if needed_to is not None and needed_to < LAST else None
        for begins, ends, _ in [*windows, *([(over, LAST, 0)] if over else [])]:
            begins = min(begins, over or begins)  # what is open after the last needed day is no gap
            if reached is not None and begins > reached and _next(reached, 1) < begins:
                first, last = _next(reached, 1), _next(begins, -1)
                facts.append({"fact": "mapping_gap", **its, "first_day": first, "last_day": last,
                              "days": (date.fromisoformat(last) - date.fromisoformat(first)).days + 1})
            reached = max(reached or FIRST, ends)
            if reached == LAST:
                break
    if before is not None:
        mapped = {row["from"] for row in mappings if row["status"] != "rejected"}
        facts += [{"fact": "old_code_unmapped", "code": code, "still_in_new_tree": code in after} for code, row in before.items()
                  if row["active"] and code not in mapped]
    return facts


def _differences(before: Tree, after: Tree) -> Dict[str, Any]:
    return {"added": [code for code in after if code not in before], "removed": [code for code in before if code not in after],
            "changed": [{"code": code, "in": sorted(part for part in {*before[code], *row} if before[code].get(part) != row.get(part))}
                        for code, row in after.items() if code in before and before[code] != row]}


def _above(code: str, trees: Iterable[Tree]) -> List[str]:
    """The codes above this one, in any of the trees; a loop is walked once."""
    found: List[str] = []
    for tree in trees:
        here, seen = tree.get(code, {}).get("parent"), {code}
        while here is not None and here not in seen:
            seen.add(here)
            if here not in found:
                found.append(here)
            here = tree.get(here, {}).get("parent")
    return found


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CodeTreeCheckBlock(UniversalBlock):
    """Facts about a tree of codes and its mapping, and its approved versions."""

    name = "code_tree_check"
    version = "1.0.0"
    description = (
        "Checks any tree of codes (accounts, cost codes, a work breakdown) and gives each finding as a named fact without a grade: a code that stands "
        "twice, a parent that is missing or inactive, a loop; in the mapping from old codes to new ones an unknown or inactive code, days that overlap, "
        "leave a gap or end before they begin, an approval by nobody or by its proposer, an old code left without a mapping. Tells which of the listed "
        "reports use a changed code, themselves or through a code above it, and which new code an old one maps to on a day. Keeps versions of a tree per "
        "customer in a file under DATA_DIR (in memory only without one): proposed by one person, approved or rejected by another, one active. Who acts is "
        "as the call says it: the program names them beside the input, from its own sign-in."
    )
    layer = 3
    tags = ["finance", "chart_of_accounts", "cost_codes", "wbs", "master_data", "approval"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    keeps = ("_trees",)
    server_words = ("tenant_id",)  # a word it does not know is refused, the server's too
    ACTIONS = ("check", "where_used", "resolve", "propose", "approve", "reject", "get", "list")
    TAKES = {
        "check": ("codes", "before", "mappings", "needed_from", "needed_to", "tree_id"),
        "where_used": ("changed", "reports", "codes", "before", "tree_id"),
        "resolve": ("code", "on", "source_system", "mappings", "tree_id", "version"),
        "propose": ("tree_id", "name", "codes", "mappings", "proposed_by", "note"),
        "approve": ("tree_id", "version", "approved_by", "note"),
        "reject": ("tree_id", "version", "rejected_by", "reason"),
        "get": ("tree_id", "version"),
        "list": (),
    }
    ui_schema = {
        "input": {"type": "json", "multiline": True,
                  "placeholder": '{"action": "check", "codes": [{"code": "1000", "name": "Works"}, {"code": "1100", "parent": "1000"}], "mappings": [{"from": "W1", "to": "1100"}]}'},
        "output": {"type": "json"},
        "quick_actions": [],
        "input_fields": [
            {"name": "tenant_id", "type": "string", "description": "The customer whose trees these are; the program says it beside the input"},
            {"name": "tree_id", "type": "string", "description": "A saved tree; its active version stands for before where none is given"},
            {"name": "version", "type": "number", "description": "Which version of the saved tree; the active one when none is said"},
            {"name": "codes", "type": "array", "required_for": ["check", "propose"],
             "description": "The tree: rows of code, parent, name, active, type, normal_side (debit or credit), note, and more (an object with anything else)"},
            {"name": "before", "type": "array", "actions": ["check", "where_used"], "description": "The tree as it was, in the same rows"},
            {"name": "mappings", "type": "array", "actions": ["check", "resolve", "propose"],
             "description": "From old to new: rows of from, to, valid_from, valid_to (both days included), source_system, status (proposed, approved, rejected), proposed_by, approved_by, note"},
            {"name": "needed_from", "type": "string", "actions": ["check"], "description": "The first day an old code needs a mapping, YYYY-MM-DD"},
            {"name": "needed_to", "type": "string", "actions": ["check"], "description": "The last day an old code needs a mapping"},
            {"name": "changed", "type": "array", "actions": ["where_used"], "description": "The changed codes; when none is said, what differs between before and codes"},
            {"name": "reports", "type": "array", "required_for": ["where_used"], "description": "Rows of report (its name) and codes (the codes it uses)"},
            {"name": "code", "type": "string", "required_for": ["resolve"], "description": "The old code"},
            {"name": "on", "type": "string", "required_for": ["resolve"], "description": "The day, YYYY-MM-DD"},
            {"name": "source_system", "type": "string", "actions": ["resolve"], "description": "Where the old code comes from"},
            {"name": "name", "type": "string", "actions": ["propose"], "description": "What the version is called"},
            {"name": "proposed_by", "type": "string", "required_for": ["propose"], "description": "Who proposes the version"},
            {"name": "approved_by", "type": "string", "required_for": ["approve"], "description": "Who approves it; not its proposer"},
            {"name": "rejected_by", "type": "string", "required_for": ["reject"], "description": "Who rejects it"},
            {"name": "reason", "type": "string", "required_for": ["reject"], "description": "Why it is rejected"},
            {"name": "note", "type": "string", "actions": ["propose", "approve"], "description": "Kept with the version"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        #: customer -> tree_id -> [version, ...], the first being version 1
        self._trees: Dict[str, Dict[str, List[Row]]] = {}

    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        try:
            action, said, _ = asked(input_data, params, self.TAKES, ("tenant_id",))
            return {"status": "success", "action": action, **copy.deepcopy(getattr(self, f"_{action}")(said))}
        except (ValueError, OverflowError) as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}

    # -- finding ------------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _tenant(said: Row) -> str:
        return text(said.get("tenant_id"), "tenant_id (the customer whose trees these are)")

    def _saved(self, said: Row) -> Tuple[str, List[Row]]:
        """The customer's own tree. Another's is not found."""
        tree_id = text(said.get("tree_id"), "tree_id")
        versions = self._trees.get(self._tenant(said), {}).get(tree_id)
        if versions is None:
            raise ValueError(f"there is no tree {tree_id!r} here")
        return tree_id, versions

    @staticmethod
    def _active(versions: List[Row]) -> Optional[Row]:
        return next((version for version in versions if version["state"] == "active"), None)

    def _version(self, said: Row, default_active: bool = True) -> Row:
        tree_id, versions = self._saved(said)
        wanted = said.get("version")
        if wanted is None and default_active:
            active = self._active(versions)
            if active is None:
                raise ValueError(f"tree {tree_id!r} has no active version; name one of 1 to {len(versions)}")
            return active
        if isinstance(wanted, str) and wanted.strip().isascii() and wanted.strip().isdigit():
            wanted = int(wanted.strip()[:9])
        if type(wanted) is not int or not 1 <= wanted <= len(versions):
            raise ValueError(f"version says which one, 1 to {len(versions)}")
        return versions[wanted - 1]

    def _was(self, said: Row) -> Optional[Tree]:
        """The tree before: as given, or the active version of the saved one."""
        if said.get("before") is not None:
            return _codes(said["before"], "before")[1]
        if said.get("tree_id") is None:
            return None
        active = self._active(self._saved(said)[1])
        return None if active is None else {row["code"]: row for row in active["codes"]}

    # -- checking -----------------------------------------------------------------------------------------------------------------

    def _look(self, said: Row, before: Optional[Tree]) -> Tuple[List[Row], List[Row], Row]:
        found, after = _codes(said.get("codes"), "codes")
        mappings = [] if said.get("mappings") is None else _mappings(said["mappings"])
        first, last = (None if said.get(name) is None else day(said[name], name) for name in NEEDED_FIELDS)
        if first is not None and last is not None and last < first:
            raise ValueError("needed_to is before needed_from")
        facts = _tree_facts(found, after)
        is_tree = not any(fact["fact"] in NO_TREE for fact in facts)
        if said.get("mappings") is not None:
            facts += _mapping_facts(mappings, before, after, first, last)
        answer = {"is_tree": is_tree, "facts": facts, "fact_count": len(facts), "code_count": len(after), "mapping_count": len(mappings)}
        if before is not None:
            answer["differences"] = _differences(before, after)
        answer["not_checked"] = ([] if said.get("mappings") is not None else ["no mappings were given"]) + (
            [] if before is not None else ["no tree before was given: whether the old codes exist, and which of them have no mapping"])
        return found, mappings, answer

    def _check(self, said: Row) -> Row:
        return self._look(said, self._was(said))[2]

    def _where_used(self, said: Row) -> Row:
        before, after = self._was(said), None if said.get("codes") is None else _codes(said["codes"], "codes")[1]
        if said.get("changed") is not None:
            if not isinstance(said["changed"], (list, tuple)) or not said["changed"]:
                raise ValueError("changed must be a list of codes")
            changed = list(dict.fromkeys(text(code, f"changed, number {at}") for at, code in enumerate(said["changed"], 1)))
        elif before is not None and after is not None:
            differences = _differences(before, after)
            changed = [*differences["added"], *differences["removed"], *(row["code"] for row in differences["changed"])]
        else:
            raise ValueError("say which codes changed (changed), or give the tree before and after (before, codes)")
        trees = [tree for tree in (before, after) if tree is not None]
        above = {code: _above(code, trees) for code in changed}
        used, untouched, listed = [], [], set()
        for at, row in enumerate(rows(said.get("reports"), "reports"), 1):
            only(row, ("report", "codes"), f"reports, row {at}")
            name, uses = text(row.get("report"), f"reports, row {at}: report (its name)"), row.get("codes")
            if not isinstance(uses, (list, tuple)):
                raise ValueError(f"reports, row {at}: codes must be the list of the codes it uses")
            its = [text(code, f"reports, row {at}: code number {n}") for n, code in enumerate(uses, 1)]
            listed.update(its)
            direct = [code for code in changed if code in its]
            through = [{"changed": code, "listed": over} for code in changed if code not in its for over in above[code] if over in its]
            if direct or through:
                used.append({"report": name, "uses": direct, "through_a_code_above": through})
            else:
                untouched.append(name)
        return {"changed": changed, "reports": used, "count": len(used), "reports_not_touched": untouched,
                "changed_codes_no_report_lists": [code for code in changed if code not in listed],
                "looked_above": bool(trees), "from": "the reports as they are listed; a report that is not listed, or a code it does not list, is not seen"}

    def _resolve(self, said: Row) -> Row:
        code, on = text(said.get("code"), "code (the old one)"), day(said.get("on"), "on (the day)")
        system = None if said.get("source_system") is None else text(said["source_system"], "source_system")
        if said.get("mappings") is not None:
            mappings = _mappings(said["mappings"])
        elif said.get("tree_id") is not None:
            mappings = self._version(said)["mappings"]
        else:
            raise ValueError("give the mappings, or the tree_id of a saved tree")
        hits = [row for row in mappings if row["from"] == code and row["status"] == "approved" and (system is None or row["source_system"] == system)
                and (row["valid_from"] or FIRST) <= on <= (row["valid_to"] or LAST)]
        if len(hits) != 1:
            others = sum(row["from"] == code for row in mappings)
            raise ValueError(f"{code} has {len(hits)} approved mappings on {on}, and one is needed"
                             + (f": to {', '.join(row['to'] + (' from ' + row['source_system'] if row['source_system'] else '') for row in hits)}" if hits
                                else f"; {others} for it in all, on other days, from another system or not approved"))
        return {"code": code, "on": on, "to": hits[0]["to"], "mapping": hits[0]}

    # -- versions -----------------------------------------------------------------------------------------------------------------

    def _propose(self, said: Row) -> Row:
        tenant, tree_id = self._tenant(said), text(said.get("tree_id"), "tree_id")
        by = text(said.get("proposed_by"), "proposed_by (who proposes it)")
        versions = self._trees.get(tenant, {}).get(tree_id, [])
        active = self._active(versions)
        found, mappings, answer = self._look(said, self._was(said) if versions else None)
        if not answer["is_tree"]:
            broken = [fact for fact in answer["facts"] if fact["fact"] in NO_TREE]
            raise ValueError(f"these codes are no tree, and nothing was saved: {'; '.join(', '.join(f'{k} {v}' for k, v in fact.items() if k != 'fact') + ': ' + fact['fact'] for fact in broken[:10])}"
                             + (f"; and {len(broken) - 10} more" if len(broken) > 10 else ""))
        version = {"version": len(versions) + 1, "state": "proposed", "name": None if said.get("name") is None else text(said["name"], "name"),
                   "replaces": active and active["version"], "proposed_by": by, "proposed_at": _now(), "decided_by": None, "decided_at": None,
                   "note": None if said.get("note") is None else text(said["note"], "note", 2000, lines=True), "decision_note": None,
                   "codes": found, "mappings": mappings}
        self._trees.setdefault(tenant, {}).setdefault(tree_id, []).append(version)
        return {"tree_id": tree_id, **self._head(version), **answer}

    def _undecided(self, said: Row) -> Tuple[str, List[Row], Row]:
        tree_id, versions = self._saved(said)
        version = self._version(said, default_active=False)
        if version["state"] != "proposed":
            raise ValueError(f"version {version['version']} of tree {tree_id!r} is {version['state']}; only a proposed one is decided on")
        return tree_id, versions, version

    def _approve(self, said: Row) -> Row:
        by = text(said.get("approved_by"), "approved_by (who approves it)")
        note = None if said.get("note") is None else text(said["note"], "note", 2000, lines=True)
        tree_id, versions, version = self._undecided(said)
        if same(by, version["proposed_by"]):
            raise ValueError(f"{by} proposed this version and cannot approve it; somebody else does")
        active = self._active(versions)
        now = active and active["version"]
        if now != version["replaces"]:
            raise ValueError(f"version {version['version']} was proposed in place of {version['replaces'] or 'none'}, and version {now} is active by now: propose it anew")
        if active is not None:
            active["state"] = "replaced"
        version.update(state="active", decided_by=by, decided_at=_now(), decision_note=note)
        return {"tree_id": tree_id, **self._head(version)}

    def _reject(self, said: Row) -> Row:
        by, reason = text(said.get("rejected_by"), "rejected_by (who rejects it)"), text(said.get("reason"), "reason", 2000, lines=True)
        tree_id, _, version = self._undecided(said)
        version.update(state="rejected", decided_by=by, decided_at=_now(), decision_note=reason)
        return {"tree_id": tree_id, **self._head(version)}

    @staticmethod
    def _head(version: Row) -> Row:
        return {**{k: v for k, v in version.items() if k not in ("codes", "mappings")}, "code_count": len(version["codes"]), "mapping_count": len(version["mappings"])}

    def _get(self, said: Row) -> Row:
        tree_id, versions = self._saved(said)
        return {"tree_id": tree_id, **self._version(said), "versions": [self._head(version) for version in versions]}

    def _list(self, said: Row) -> Row:
        trees = [{"tree_id": tree_id, "active_version": (self._active(versions) or {}).get("version"), "versions": [self._head(version) for version in versions]}
                 for tree_id, versions in self._trees.get(self._tenant(said), {}).items()]
        return {"trees": trees, "count": len(trees)}
