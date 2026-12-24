"""Money compare - two lists of money, or two saved sets, compared group by group; a run keeps its differences until a person closes each.

What is compared is the caller's: actual against budget by account, bank against ledger by reference, one company against
another by the pair of them. The period, the company and the currency are always part of a group, so nothing is netted across
them. Records of one group are added; two groups agree when their sums are equal, or within the tolerance that was said, which
is zero when none was. A sum hides errors that cancel out inside a group, so a pair that agrees with another number of
records on each side is named.

A run is kept with every difference open. A difference is closed by a named person with a reason, once. The block says what
differs; it does not say why, how grave it is, or that somebody may leave it.

Ported and rebuilt: the comparison and the register of open differences.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Tuple

from app.core.http_errors import error_kind
from app.core.money_rows import amount_of, currency_of, date_of, nothing, number_of, period_of, text_of, written
from app.core.money_steps import to_step
from app.core.one_call import one_call
from app.core.product_says import terms
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

SIDES = ("left", "right")
ALWAYS = ("period", "entity_id", "currency")
#: Two of these on one side are two tellings of the same money, and a sum over both counts it twice.
TELLINGS = ("scenario", "version")
SAVED = ("source", "kind", "batch_id", "where")


def _key(name: Any) -> str:
    return re.sub(r"\W+", "_", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name).strip())).strip("_").lower()


def _some(found: List[Any], most: int) -> Dict[str, Any]:
    """A list that says how long it is, also where only its first entries are shown."""
    return {"count": len(found), "shown": found[:most], **({"not_shown": len(found) - most} if len(found) > most else {})}


def _whole(value: Any, name: str, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(f"{name} must be a whole number from {least} up")
    return value


def _names(value: Any, name: str) -> List[str]:
    value = [value] if isinstance(value, str) else value
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and _key(v) for v in value):
        raise ValueError(f"{name} must be a list of field names")
    return list(dict.fromkeys(_key(v) for v in value))


def _of_side(f: Mapping[str, Any], name: str, side: str) -> Dict[str, Any]:
    """What ``names`` or ``fill`` says of one side: {"left": {...}, "right": {...}}."""
    both = f.get(name) or {}
    if not isinstance(both, Mapping) or set(both) - set(SIDES) or not all(isinstance(v, Mapping) for v in both.values()):
        raise ValueError(f"{name} must be an object of left and right, each an object of fields")
    return {_key(k): v for k, v in (both.get(side) or {}).items() if not nothing(v)}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MoneyCompareBlock(UniversalBlock):
    """Two sets of money compared by the caller's group fields; the differences of a run stay open until a person closes them."""

    name = "money_compare"
    version = "1.0.0"
    description = (
        "Compares two lists of money records, or two sets saved in money_records, by the caller's own group fields: actual against "
        "budget, bank against ledger, one company against another. The period, the company and the currency are always part of the "
        "group. Exact decimals; the tolerance is the caller's, or zero. Says what matches, what differs, what is on one side only and "
        "what has no group, with the records behind each. A run keeps its differences open until a named person closes each with a "
        "reason. It gives no cause and no severity. One customer (tenant_id) never sees another's runs."
    )
    layer = 3
    tags = ["domain", "finance", "reconciliation", "compare", "records", "deterministic"]
    requires: List[str] = ["money_records"]
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    OPERATIONS = ("compare", "open_run", "runs", "differences", "close")
    TAKES_FIELDS = ("operation", "tenant_id", "left", "right", "group_by", "names", "fill", "turn_sign", "tolerance", "tolerance_percent", "name",
                    "run_id", "difference_id", "state", "person", "reason", "limit", "offset")
    TERMS = ("tenant_id", "group_by", "tolerance", "tolerance_percent")
    keeps = ("_runs",)
    ui_schema = {
        "input": {"type": "json", "multiline": True, "placeholder":
                  '{"operation": "compare", "left": [], "right": [], "group_by": ["account_id"]}'},
        "output": {"type": "json"},
        "input_fields": [
            {"name": "tenant_id", "type": "string", "label": "Whose records these are; said by the program. Needed for saved sets and for runs"},
            {"name": "left", "type": "json", "label": "A list of records, or a saved set: {kind, source, batch_id, where} as money_records takes them"},
            {"name": "right", "type": "json", "label": "The other side, the same way; the plan or the statement that the left is held against"},
            {"name": "group_by", "type": "array", "label": "The fields that make a group, beside period, entity_id and currency, which always do"},
            {"name": "names", "type": "object", "label": "What a side calls a field: {\"right\": {\"entity_id\": \"counterparty_id\", \"amount\": \"books_amount\"}}"},
            {"name": "fill", "type": "object", "label": "What the records of a side do not say: {\"left\": {\"entity_id\": \"E1\"}}"},
            {"name": "turn_sign", "type": "string", "label": "The side whose amounts are written the other way round", "options": list(SIDES)},
            {"name": "tolerance", "type": "json", "label": "What two sums may differ: an amount, or {currency: amount}; nothing unless said"},
            {"name": "tolerance_percent", "type": "number", "label": "The same as a part of the right side; where both are said, both must hold"},
            {"name": "name", "type": "string", "label": "What the caller calls the run"},
            {"name": "run_id", "type": "string", "label": "One run"},
            {"name": "difference_id", "type": "string", "label": "One difference of the run"},
            {"name": "state", "type": "string", "label": "Which differences are shown; all unless said", "options": ["open", "closed"]},
            {"name": "person", "type": "string", "label": "Who closes the difference; the program names the person, from its own sign-in"},
            {"name": "reason", "type": "string", "label": "Why it is closed"},
            {"name": "limit", "type": "integer", "label": "How many entries of a list are shown, 200 unless said"},
            {"name": "offset", "type": "integer", "label": "How many entries are passed over first"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self._runs: Dict[str, Dict[str, Dict[str, Any]]] = {}  # tenant -> run_id -> run with its differences

    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        operation = None
        try:
            beside = {k: v for k, v in (params or {}).items() if k != "input" and not nothing(v)}
            inside = {} if all(name in beside for name in input_data) else input_data  # called with its fields alone, both places are one
            f = one_call(inside, beside, self.TAKES_FIELDS, (("operation", "action"),))
            operation = f.get("operation")
            if operation not in self.OPERATIONS:
                raise ValueError(f"operation {str(operation)[:40]!r} is not known" if operation else "operation is required")
            for name in self.TERMS:
                f.update(terms(inside, beside, self.config, (name,)))
            most = _whole(f.get("limit", 200), "limit", 1)
            if operation == "compare":
                answer = self._shown(await self._compared(f), most)
            elif operation == "open_run":
                answer = await self._open_run(f, most)
            elif operation == "runs":
                answer = {"runs": _some([self._summary(run) for run in self._runs.get(self._need(f, "tenant_id")[0], {}).values()], most)}
            elif operation == "differences":
                answer = self._differences(f, most)
            else:
                answer = self._close(f, "the program" if "person" in beside else "the request")
        except ValueError as exc:
            return {"status": "error", "operation": operation, "error": str(exc), "error_kind": error_kind(exc),
                    **({} if operation in self.OPERATIONS else {"available_operations": list(self.OPERATIONS)})}
        return {"status": "success", "operation": operation, **answer}

    @staticmethod
    def _need(f: Mapping[str, Any], *names: str) -> List[str]:
        lacks = [name for name in names if nothing(f.get(name))]
        if lacks:
            raise ValueError(f"{', '.join(lacks)} is required")
        return [text_of(f[name], name) for name in names]

    # -- the two sides ---------------------------------------------------------------

    async def _side(self, f: Mapping[str, Any], side: str) -> List[Mapping[str, Any]]:
        """The records of one side: as given, or as money_records keeps them."""
        said = f.get(side)
        if isinstance(said, (list, tuple)):
            for at, record in enumerate(said):
                if not isinstance(record, Mapping):
                    raise ValueError(f"{side}[{at}] is no record")
            return list(said)
        if not isinstance(said, Mapping) or not said or set(said) - set(SAVED):
            raise ValueError(f"{side} must be a list of records, or a saved set of money_records: an object of {', '.join(SAVED)}")
        tenant, = self._need(f, "tenant_id")
        keeper = self.resolve_block("money_records")
        if keeper is None:
            raise ValueError("money_records is not here: give the records as lists")
        told = await keeper.execute({"operation": "records", "limit": 10**9, **said}, {"tenant_id": tenant})
        answer = told.get("result") or {}
        if told.get("status") == "error":
            raise ValueError(f"{side}: {answer.get('error')}")
        return answer["records"]

    def _placed(self, f: Mapping[str, Any], side: str, records: List[Mapping[str, Any]], fields: List[str]) -> Tuple[Dict[Tuple[str, ...], Dict[str, Any]], List[Dict[str, Any]]]:
        """Each group's sum and records; and the records that say too little to stand in a group."""
        called, fill = _of_side(f, "names", side), _of_side(f, "fill", side)
        turned = -1 if f.get("turn_sign") == side else 1
        groups: Dict[Tuple[str, ...], Dict[str, Any]] = {}
        without: List[Dict[str, Any]] = []
        tellings: Dict[str, set] = {name: set() for name in TELLINGS if name not in fields}

        def of(record: Mapping[str, Any], field: str) -> Any:
            value = record.get(str(called.get(field, field)))
            return fill.get(field) if nothing(value) else value

        for at, record in enumerate(records):
            ref = str(record.get("ref") or f"{side}[{at}]")
            try:
                if nothing(of(record, "currency")):
                    raise ValueError("no currency is said")
                code = currency_of(of(record, "currency"))
                if nothing(of(record, "amount")):
                    raise ValueError(f"no {called.get('amount', 'amount')} is said")
                amount = amount_of(of(record, "amount"), code) * turned
                key: Dict[str, Optional[str]] = {}
                for field in fields:
                    value = of(record, field)
                    if field == "period" and nothing(value) and not nothing(of(record, "date")):
                        value = date_of(of(record, "date"))[:7]
                    key[field] = None if nothing(value) else written(amount) if field == "amount" else code if field == "currency" else period_of(value) if field == "period" else (
                        date_of(value, field) if field == "date" else text_of(value, field))
                for name, found in tellings.items():
                    if not nothing(of(record, name)):
                        found.add(text_of(of(record, name), name))
            except ValueError as why:
                raise ValueError(f"{ref}: {why}. Nothing was compared") from None
            lacks = [field for field, value in key.items() if value is None]
            if lacks:
                without.append({"side": side, "ref": ref, "lacks": lacks, "key": {k: v for k, v in key.items() if v is not None}, "currency": code, "amount": written(amount)})
                continue
            group = groups.setdefault(tuple(str(key[field]) for field in fields), {"sum": Decimal(0), "refs": []})
            group["sum"] += amount
            group["refs"].append(ref)
        for name, found in tellings.items():
            if len(found) > 1:
                raise ValueError(f"the {side} side holds {name} {', '.join(sorted(found))}: added up, the same money counts more than once. "
                                 f"Choose one, or put {name} in group_by")
        return groups, without

    @staticmethod
    def _allowed(f: Mapping[str, Any], code: str, right: Decimal) -> Decimal:
        """What the two sums of a group may differ. Nothing said is nothing allowed; where both are said, the smaller holds."""
        limits = []
        said = f.get("tolerance")
        if isinstance(said, Mapping):
            by_code = {currency_of(k, "the currency of tolerance"): number_of(v, "tolerance") for k, v in said.items()}
            limits += [by_code.get(code, Decimal(0)), *(v for v in by_code.values() if v < 0)]
        elif said is not None:
            limits.append(number_of(said, "tolerance"))
        if f.get("tolerance_percent") is not None:
            limits.append(abs(right) * number_of(f["tolerance_percent"], "tolerance_percent") / 100)
        if any(limit < 0 for limit in limits):
            raise ValueError("tolerance and tolerance_percent must be zero or more")
        return min(limits, default=Decimal(0))

    async def _compared(self, f: Mapping[str, Any]) -> Dict[str, Any]:
        if f.get("group_by") is None:
            raise ValueError("group_by is required: the fields two records must share to be of one group, beside period, entity_id and currency")
        if f.get("turn_sign") not in (None, *SIDES):
            raise ValueError("turn_sign must be left or right")
        fields = list(dict.fromkeys((*_names(f["group_by"], "group_by"), *ALWAYS)))
        self._allowed(f, "USD", Decimal(1))  # a tolerance that is none is refused before anything is compared
        records = {side: await self._side(f, side) for side in SIDES}
        if not records["left"] and not records["right"]:
            raise ValueError("there are no records on either side: nothing was compared")
        left, without_left = self._placed(f, "left", records["left"], fields)
        right, without_right = self._placed(f, "right", records["right"], fields)
        without = without_left + without_right
        if not left and not right:
            lacks = sorted({field for w in without for field in w["lacks"]})
            raise ValueError(f"nothing was compared: no record says {', '.join(lacks)}. Name the field with names, or say it for a side with fill")
        at = fields.index("currency")
        matched: List[Dict[str, Any]] = []
        found: List[Dict[str, Any]] = []
        for key in sorted({*left, *right}):
            one, other = left.get(key), right.get(key)
            a, b = one["sum"] if one else Decimal(0), other["sum"] if other else Decimal(0)
            entry = {"key": dict(zip(fields, key)), "currency": key[at], "left": written(a) if one else None, "right": written(b) if other else None,
                     "difference": written(a - b), "left_refs": one["refs"] if one else [], "right_refs": other["refs"] if other else []}
            if one and other and abs(a - b) <= self._allowed(f, key[at], b):
                matched.append(entry)
            else:
                found.append({"what": "different" if one and other else "only_left" if one else "only_right", **entry})
        for lost in without:
            amount = Decimal(lost["amount"]) * (1 if lost["side"] == "left" else -1)
            found.append({"what": "no_group", "key": lost["key"], "lacks": lost["lacks"], "currency": lost["currency"], "left": lost["amount"] if lost["side"] == "left" else None,
                          "right": lost["amount"] if lost["side"] == "right" else None, "difference": written(amount),
                          "left_refs": [lost["ref"]] if lost["side"] == "left" else [], "right_refs": [lost["ref"]] if lost["side"] == "right" else []})
        return {
            "group_by": fields, "records": {side: len(records[side]) for side in SIDES}, "matched": matched, "found": found,
            "totals": self._totals(left, right, without, at, found),
            "read_as": {**{name: f[name] for name in ("names", "fill", "turn_sign") if f.get(name)},
                        "tolerance": f["tolerance"] if f.get("tolerance") is not None else "0" if f.get("tolerance_percent") is None else None,
                        "tolerance_percent": f.get("tolerance_percent"), "difference": "left less right"},
        }

    @staticmethod
    def _totals(left: Mapping[Tuple[str, ...], Any], right: Mapping[Tuple[str, ...], Any], without: List[Dict[str, Any]], at: int, found: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Each currency by itself, every record in it, whether it stood in a group or not."""
        sums: Dict[str, Dict[str, Decimal]] = {}
        for side, groups in (("left", left), ("right", right)):
            for key, group in groups.items():
                sums.setdefault(key[at], dict.fromkeys(SIDES, Decimal(0)))[side] += group["sum"]
        for lost in without:
            sums.setdefault(lost["currency"], dict.fromkeys(SIDES, Decimal(0)))[lost["side"]] += Decimal(lost["amount"])
        return [{"currency": code, "left": written(s["left"]), "right": written(s["right"]), "difference": written(s["left"] - s["right"]),
                 "in_differences": written(to_step(sum((Decimal(d["difference"]) for d in found if d["currency"] == code), Decimal(0)), code))}
                for code, s in sorted(sums.items())]

    @staticmethod
    def _shown(compared: Dict[str, Any], most: int) -> Dict[str, Any]:
        matched, found = compared["matched"], compared["found"]
        let = [m for m in matched if Decimal(m["difference"]) != 0]
        uneven = [m for m in matched if len(m["left_refs"]) != len(m["right_refs"])]
        return {
            **{k: compared[k] for k in ("group_by", "records", "totals", "read_as")}, "agrees": not found,
            "matched": _some([{k: m[k] for k in ("key", "left", "right", "difference")} for m in matched], most),
            **{what: _some([{k: v for k, v in d.items() if k != "what"} for d in found if d["what"] == what], most)
               for what in ("different", "only_left", "only_right", "no_group")},
            "matched_within_tolerance": _some([{k: m[k] for k in ("key", "difference")} for m in let], most),
            "matched_with_other_counts": _some([{"key": m["key"], "left_refs": m["left_refs"], "right_refs": m["right_refs"]} for m in uneven], most),
        }

    # -- runs ----------------------------------------------------------------------------

    async def _open_run(self, f: Mapping[str, Any], most: int) -> Dict[str, Any]:
        tenant, = self._need(f, "tenant_id")
        compared = await self._compared(f)
        same = hashlib.sha256(json.dumps([str(f.get("name") or ""), compared], sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
        runs = self._runs.get(tenant, {})
        again = next((run for run in runs.values() if run["print"] == same), None)
        if again:
            return {"opened_already": True, **self._summary(again)}
        shown = self._shown(compared, most)
        run_id = f"run-{len(runs) + 1}"
        run = {
            "run_id": run_id, **({"name": text_of(f["name"], "name")} if f.get("name") else {}), "opened_at": _now(), "print": same,
            "left_is": f["left"] if isinstance(f["left"], Mapping) else "records given with the call",
            "right_is": f["right"] if isinstance(f["right"], Mapping) else "records given with the call",
            **{k: compared[k] for k in ("group_by", "records", "totals", "read_as")}, "matched": len(compared["matched"]),
            **{k: shown[k]["count"] for k in ("matched_within_tolerance", "matched_with_other_counts")},
            "differences": [{"difference_id": f"d-{n}", "state": "open", **d} for n, d in enumerate(compared["found"], 1)],
        }
        self._runs.setdefault(tenant, {})[run_id] = run
        return {**self._summary(run), "differences": _some(run["differences"], most),
                **{k: shown[k] for k in ("matched_within_tolerance", "matched_with_other_counts")}}

    @staticmethod
    def _summary(run: Mapping[str, Any]) -> Dict[str, Any]:
        still = [d for d in run["differences"] if d["state"] == "open"]
        sums: Dict[str, Decimal] = {}
        for d in still:
            sums[d["currency"]] = sums.get(d["currency"], Decimal(0)) + Decimal(d["difference"])
        return {**{k: v for k, v in run.items() if k not in ("print", "differences")}, "open": len(still), "closed": len(run["differences"]) - len(still),
                "open_by_currency": {code: written(total) for code, total in sorted(sums.items())}}

    def _run(self, f: Mapping[str, Any]) -> Dict[str, Any]:
        tenant, run_id = self._need(f, "tenant_id", "run_id")
        run = self._runs.get(tenant, {}).get(run_id)
        if run is None:
            raise ValueError(f"there is no run {run_id[:60]!r}")
        return run

    def _differences(self, f: Mapping[str, Any], most: int) -> Dict[str, Any]:
        run, state = self._run(f), f.get("state")
        if state not in (None, "open", "closed"):
            raise ValueError("state must be open or closed")
        found = [d for d in run["differences"] if state in (None, d["state"])]
        start = _whole(f.get("offset", 0), "offset", 0)
        return {**self._summary(run), "count": len(found), "differences": found[start:start + most], "offset": start, "more": len(found) > start + most}

    def _close(self, f: Mapping[str, Any], said_by: str) -> Dict[str, Any]:
        run = self._run(f)
        wanted, person, reason = self._need(f, "difference_id", "person", "reason")
        found = next((d for d in run["differences"] if d["difference_id"] == wanted), None)
        if found is None:
            raise ValueError(f"{run['run_id']} has no difference {wanted[:60]!r}")
        if found["state"] != "open":
            raise ValueError(f"{wanted} was closed by {found['closed']['person']} at {found['closed']['at']}; a closed one is not changed")
        found.update(state="closed", closed={"person": person, "named_by": said_by, "reason": reason, "at": _now()})
        summary = self._summary(run)
        return {"run_id": run["run_id"], "difference": found, "open": summary["open"], "closed": summary["closed"], "open_by_currency": summary["open_by_currency"]}
