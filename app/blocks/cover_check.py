"""Certificates with an end date - insurance, licence, permit - and what of the required cover stands on a day.

A cover is what a certificate says: who issued it, its number, whom it names, what it covers, from when to when, for what sum. The block
keeps covers, renewals, withdrawals and incidents, and compares them with what the caller requires. It has no list of its own: which covers
are needed is said by the contract, the law or the platform's terms. A cover that ran out, is missing or was withdrawn is never taken as
standing. The program says the day; there is no clock here.

A kind of cover is matched by its name alone. Whether another kind would do as well is not decided here, so the kinds that a party does hold
are given beside every one that is missing.
"""

from __future__ import annotations

import copy
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import Any, Dict, List, Optional, Tuple

from app.core.asked import asked, day, only, rows, same, text
from app.core.http_errors import error_kind
from app.core.product_says import number
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

REQUIRED_PARTS = ("kind", "sum", "currency", "insured", "source")

Row = Dict[str, Any]


def _sum(said: Row, where: str = "") -> Tuple[Optional[str], Optional[str]]:
    """A sum with its currency, or neither."""
    if said.get("sum") is None:
        if said.get("currency") is not None:
            raise ValueError(f"{where}currency is given and no sum")
        return None, None
    amount = number(said["sum"], f"{where}sum")
    if amount <= 0 or amount.as_tuple().exponent < -8 or amount.adjusted() > 17:
        raise ValueError(f"{where}sum must be above zero, with no more than 18 digits before the point and 8 after it")
    currency = text(said.get("currency"), f"{where}currency (a sum has one)").upper()
    if not (len(currency) == 3 and currency.isascii() and currency.isalpha()):
        raise ValueError(f"{where}currency must be a currency's three letters, not {currency[:20]!r}")
    return format(amount, "f"), currency


def _last_day(cover: Row) -> str:
    """The last day a cover stands: its end, or the day before it was withdrawn."""
    if cover["withdrawn"] is None:
        return cover["valid_to"]
    return min(cover["valid_to"], (date.fromisoformat(cover["withdrawn"]["from_day"]) - timedelta(days=1)).isoformat())


def _stands(cover: Row, on: str) -> str:
    if on < cover["valid_from"]:
        return "not_yet_valid"
    if on <= _last_day(cover):
        return "in_force"
    return "expired" if on > cover["valid_to"] else "withdrawn"


class CoverCheckBlock(UniversalBlock):
    """A register of dated covers, and which of the required ones stand on a day."""

    name = "cover_check"
    version = "1.0.0"
    description = (
        "Keeps the certificates of a contractor or provider that run out (insurance, licence, permit) per customer in a file under DATA_DIR, in memory "
        "only without one: issuer, number, insured party, kind of cover, sum and currency, first and last day, file. Registers, renews and withdraws "
        "them. On a given day it says for each cover the caller requires, with its sum, whether it is in force, missing, expired, not yet valid, withdrawn, "
        "below the required sum, in another currency or in another name; the required list comes from the contract, the law or the platform's terms and is "
        "never built in. Lists what runs out within a given number of days, and records an incident with the covers that stood on that day. Kinds are "
        "matched by name; sums are not converted or added up to reach a requirement. It does not open the file or ask the issuer."
    )
    layer = 3
    tags = ["insurance", "licence", "permit", "contractor", "marketplace", "compliance"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    keeps = ("_covers", "_incidents")
    server_words = ("tenant_id",)  # a word it does not know is refused, the server's too
    ACTIONS = ("register", "renew", "withdraw", "check", "running_out", "record_incident", "list", "incidents")
    TAKES = {
        "register": ("party", "kind", "issuer", "number", "insured", "sum", "currency", "valid_from", "valid_to", "file"),
        "renew": ("cover_id", "issuer", "number", "insured", "sum", "currency", "valid_from", "valid_to", "file"),
        "withdraw": ("cover_id", "from_day", "reason"),
        "check": ("party", "on", "required"),
        "running_out": ("party", "on", "within_days"),
        "record_incident": ("incident_id", "party", "on", "what", "severity", "required"),
        "list": ("party",),
        "incidents": ("party", "incident_id"),
    }
    ui_schema = {
        "input": {"type": "json", "multiline": True,
                  "placeholder": '{"action": "check", "party": "the contractor", "on": "2027-03-01", "required": [{"kind": "public liability", "sum": "1000000", "currency": "EUR", "source": "contract, clause 12"}]}'},
        "output": {"type": "json"},
        "quick_actions": [],
        "input_fields": [
            {"name": "tenant_id", "type": "string", "description": "The customer whose register this is; the program says it beside the input"},
            {"name": "party", "type": "string", "required_for": ["register", "check", "record_incident"], "description": "The contractor or provider"},
            {"name": "cover_id", "type": "string", "required_for": ["renew", "withdraw"], "description": "The cover, as register gave it"},
            {"name": "kind", "type": "string", "required_for": ["register"], "description": "What is covered, in the certificate's words"},
            {"name": "issuer", "type": "string", "required_for": ["register"], "description": "The insurer or the authority"},
            {"name": "number", "type": "string", "required_for": ["register"], "description": "The certificate's number"},
            {"name": "insured", "type": "string", "required_for": ["register"], "description": "Whom the certificate names"},
            {"name": "sum", "type": "string", "actions": ["register", "renew"], "description": "The sum it covers, where it has one"},
            {"name": "currency", "type": "string", "actions": ["register", "renew"], "description": "The currency of the sum"},
            {"name": "valid_from", "type": "string", "required_for": ["register", "renew"], "description": "The first day, YYYY-MM-DD"},
            {"name": "valid_to", "type": "string", "required_for": ["register", "renew"], "description": "The last day, still covered"},
            {"name": "file", "type": "string", "actions": ["register", "renew"], "description": "Where the certificate is kept; a reference that is not opened"},
            {"name": "from_day", "type": "string", "required_for": ["withdraw"], "description": "The first day the cover no longer stands"},
            {"name": "reason", "type": "string", "required_for": ["withdraw"], "description": "Why it is withdrawn"},
            {"name": "on", "type": "string", "required_for": ["check", "running_out", "record_incident"], "description": "The day, YYYY-MM-DD"},
            {"name": "required", "type": "array", "required_for": ["check"],
             "description": "What the contract, the law or the platform's terms require: rows of kind, sum and currency, insured, source (where it is said)"},
            {"name": "within_days", "type": "number", "required_for": ["running_out"], "description": "How many days ahead"},
            {"name": "incident_id", "type": "string", "required_for": ["record_incident"], "description": "The incident's own number"},
            {"name": "what", "type": "string", "required_for": ["record_incident"], "description": "What happened"},
            {"name": "severity", "type": "string", "actions": ["record_incident"], "description": "As the caller grades it, in its own words"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        #: customer -> cover_id -> cover, and customer -> incident_id -> incident
        self._covers: Dict[str, Dict[str, Row]] = {}
        self._incidents: Dict[str, Dict[str, Row]] = {}

    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        try:
            action, said, _ = asked(input_data, params, self.TAKES, ("tenant_id",))
            tenant = text(said.get("tenant_id"), "tenant_id (the customer whose register this is)")
            act = {"list": self._listed, "incidents": self._told}.get(action) or getattr(self, f"_{action}")
            return {"status": "success", "action": action, **copy.deepcopy(act(tenant, said))}
        except (ValueError, OverflowError) as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}

    # -- the register -------------------------------------------------------------------------------------------------------------

    def _of(self, tenant: str, party: str) -> List[Row]:
        return [cover for cover in self._covers.get(tenant, {}).values() if same(cover["party"], party)]

    def _cover(self, tenant: str, said: Row) -> Row:
        """The customer's own cover. Another's is not found."""
        cover_id = text(said.get("cover_id"), "cover_id")
        cover = self._covers.get(tenant, {}).get(cover_id)
        if cover is None:
            raise ValueError(f"there is no cover {cover_id!r} here")
        return cover

    @staticmethod
    def _read(said: Row) -> Row:
        found: Row = {name: text(said.get(name), name) for name in ("party", "kind", "issuer", "number", "insured")}
        found["sum"], found["currency"] = _sum(said)
        found["valid_from"], found["valid_to"] = day(said.get("valid_from"), "valid_from"), day(said.get("valid_to"), "valid_to")
        if found["valid_to"] < found["valid_from"]:
            raise ValueError(f"valid_to {found['valid_to']} is before valid_from {found['valid_from']}")
        found["file"] = None if said.get("file") is None else text(said["file"], "file", 1000)
        return found

    def _keep(self, tenant: str, cover: Row, renews: Optional[str]) -> Row:
        """One certificate once: a second with its number, from its issuer, for the same party and kind is it again, or a mistake."""
        for other in self._of(tenant, cover["party"]):
            if other["cover_id"] != renews and all(same(other[name], cover[name]) for name in ("kind", "issuer", "number")) and (
                    other["valid_from"] <= cover["valid_to"] and cover["valid_from"] <= _last_day(other)):
                if renews is None and other["withdrawn"] is None and all(other[name] == cover[name] for name in cover):
                    return {**other, "already_registered": True}
                raise ValueError(f"certificate {cover['number']} of {cover['issuer']} for {cover['kind']} is registered as {other['cover_id']}, from {other['valid_from']} "
                                 f"to {other['valid_to']}, and stands on some of the same days with other content: withdraw that one, or renew it")
        mine = self._covers.setdefault(tenant, {})
        cover = {"cover_id": f"cover-{len(mine) + 1}", **cover, "renews": renews, "renewed_by": None, "withdrawn": None}
        mine[cover["cover_id"]] = cover
        return cover

    def _register(self, tenant: str, said: Row) -> Row:
        return {"cover": self._keep(tenant, self._read(said), None)}

    def _renew(self, tenant: str, said: Row) -> Row:
        old = self._cover(tenant, said)
        if old["withdrawn"] is not None or old["renewed_by"] is not None:
            raise ValueError(f"{old['cover_id']} was " + (f"renewed by {old['renewed_by']}: renew that one" if old["renewed_by"] else "withdrawn: register the new certificate"))
        same_sum = said.get("sum") is None and said.get("currency") is None
        cover = self._read({**{name: old[name] for name in ("party", "kind", "issuer", "number", "insured")},
                            **({"sum": old["sum"], "currency": old["currency"]} if same_sum else {}),
                            **{k: v for k, v in said.items() if k not in ("tenant_id", "cover_id")}})
        if cover["valid_to"] <= old["valid_to"]:
            raise ValueError(f"valid_to {cover['valid_to']} is no later than that of {old['cover_id']}, {old['valid_to']}: it renews nothing")
        new = self._keep(tenant, cover, old["cover_id"])
        old["renewed_by"] = new["cover_id"]
        between = (date.fromisoformat(new["valid_from"]) - date.fromisoformat(old["valid_to"])).days - 1
        return {"cover": new, "days_without_cover_between": max(0, between), "taken_from_the_old_one": [
            name for name in ("issuer", "number", "insured") if said.get(name) is None] + (["sum", "currency"] if same_sum and old["sum"] is not None else [])}

    def _withdraw(self, tenant: str, said: Row) -> Row:
        cover = self._cover(tenant, said)
        from_day, reason = day(said.get("from_day"), "from_day (the first day it no longer stands)"), text(said.get("reason"), "reason", 2000, lines=True)
        if cover["withdrawn"] is not None:
            raise ValueError(f"{cover['cover_id']} is withdrawn already, from {cover['withdrawn']['from_day']}")
        if not cover["valid_from"] <= from_day <= cover["valid_to"]:
            raise ValueError(f"{cover['cover_id']} is from {cover['valid_from']} to {cover['valid_to']}, and from_day is one of these days; the first of them when it never stood")
        cover["withdrawn"] = {"from_day": from_day, "reason": reason}
        return {"cover": cover}

    def _listed(self, tenant: str, said: Row) -> Row:
        covers = list(self._covers.get(tenant, {}).values()) if said.get("party") is None else self._of(tenant, text(said["party"], "party"))
        return {"covers": covers, "count": len(covers)}

    # -- on a day -----------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _wanted(value: Any) -> List[Row]:
        if value is None:
            raise ValueError("required says which covers are needed, as the contract, the law or the platform's terms have it (rows of kind, sum, currency, insured, source); "
                             "there is no list here to take in its place")
        if isinstance(value, (list, tuple)):
            value = [{"kind": row} if isinstance(row, str) else row for row in value]
        wanted = []
        for at, row in enumerate(rows(value, "required"), 1):
            where = f"required, row {at}: "
            only(row, REQUIRED_PARTS, where[:-2])
            amount, currency = _sum(row, where)
            wanted.append({"kind": text(row.get("kind"), f"{where}kind"), "sum": amount, "currency": currency,
                           **{name: None if row.get(name) is None else text(row[name], f"{where}{name}", 1000) for name in ("insured", "source")}})
        return wanted

    def _held(self, tenant: str, party: str, on: str, wanted: List[Row]) -> Row:
        """Each required cover by itself. One certificate alone has to answer it: sums are not added up, only shown together."""
        mine, results = self._of(tenant, party), []
        for need in wanted:
            its = []
            for cover in (cover for cover in mine if same(cover["kind"], need["kind"])):
                state = _stands(cover, on)
                if state == "in_force" and need["insured"] is not None and not same(cover["insured"], need["insured"]):
                    state = "other_name"
                if state == "in_force" and need["sum"] is not None:
                    if cover["sum"] is None:
                        state = "sum_not_stated"
                    elif cover["currency"] != need["currency"]:
                        state = "other_currency"
                    elif Decimal(cover["sum"]) < Decimal(need["sum"]):
                        state = "below_required_sum"
                its.append({"state": state, **{name: cover[name] for name in ("cover_id", "issuer", "number", "insured", "sum", "currency", "valid_from", "valid_to", "file")},
                            "last_day": _last_day(cover)})
            states = [cover["state"] for cover in its]
            nearest = ("in_force", "below_required_sum", "other_currency", "sum_not_stated", "other_name", "withdrawn", "expired", "not_yet_valid")
            result = {**need, "state": next((state for state in nearest if state in states), "missing"), "covers": its}
            if not its:
                result["kinds_held"] = sorted({cover["kind"] for cover in mine if _stands(cover, on) == "in_force"})
            short = [cover for cover in its if cover["state"] == "below_required_sum"]
            if result["state"] == "below_required_sum":
                with localcontext() as exact:
                    exact.prec = 60
                    result["all_short_ones_together"] = format(sum((Decimal(cover["sum"]) for cover in short), Decimal(0)), "f")
            results.append(result)
        return {"party": party, "on": on, "all_in_force": all(row["state"] == "in_force" for row in results), "required": results,
                "not_in_force": [{"kind": row["kind"], "state": row["state"], "source": row["source"]} for row in results if row["state"] != "in_force"]}

    def _check(self, tenant: str, said: Row) -> Row:
        party, on = text(said.get("party"), "party"), day(said.get("on"), "on (the day)")
        return self._held(tenant, party, on, self._wanted(said.get("required")))

    def _running_out(self, tenant: str, said: Row) -> Row:
        on, within = day(said.get("on"), "on (the day)"), said.get("within_days")
        if isinstance(within, str) and within.strip().isascii() and within.strip().isdigit():
            within = int(within.strip()[:9])
        if type(within) is not int or not 0 <= within <= 36500:
            raise ValueError("within_days says how many days ahead, a whole number from 0 to 36500")
        until = (date.fromisoformat(on) + timedelta(days=min(within, (date.max - date.fromisoformat(on)).days))).isoformat()
        covers = list(self._covers.get(tenant, {}).values())
        if said.get("party") is not None:
            covers = self._of(tenant, text(said["party"], "party"))
        found = []
        for cover in covers:
            last = _last_day(cover)
            if _stands(cover, on) != "in_force" or last > until:
                continue
            after = (date.fromisoformat(last) + timedelta(days=1)).isoformat() if last < date.max.isoformat() else last
            then = next((self._covers[tenant][cover_id] for cover_id in [cover["renewed_by"]] if cover_id is not None), None)
            found.append({**{name: cover[name] for name in ("party", "cover_id", "kind", "issuer", "number", "insured", "valid_to")}, "last_day": last,
                          "days_left": (date.fromisoformat(last) - date.fromisoformat(on)).days, "renewed_by": cover["renewed_by"],
                          "renewal_stands_the_day_after": then is not None and _stands(then, after) == "in_force"})
        found.sort(key=lambda row: (row["last_day"], row["party"], row["cover_id"]))
        return {"on": on, "until": until, "running_out": found, "count": len(found)}

    # -- incidents ----------------------------------------------------------------------------------------------------------------

    def _record_incident(self, tenant: str, said: Row) -> Row:
        """With the covers as they stood that day, as the register knows them now; a later renewal or withdrawal does not change it."""
        incident: Row = {"incident_id": text(said.get("incident_id"), "incident_id"), "party": text(said.get("party"), "party"), "on": day(said.get("on"), "on (the day)"),
                         "what": text(said.get("what"), "what (happened)", 5000, lines=True),
                         "severity": None if said.get("severity") is None else text(said["severity"], "severity")}
        wanted = None if said.get("required") is None else self._wanted(said["required"])
        there = self._incidents.get(tenant, {}).get(incident["incident_id"])
        if there is not None:
            if all(there[name] == value for name, value in incident.items()) and there["required"] == wanted:
                return {"incident": there, "already_recorded": True}
            raise ValueError(f"incident {incident['incident_id']!r} is recorded with other content; a record is not written over")
        incident["covers_in_force"] = copy.deepcopy([cover for cover in self._of(tenant, incident["party"]) if _stands(cover, incident["on"]) == "in_force"])
        incident["required"] = wanted
        incident["check"] = None if wanted is None else copy.deepcopy(self._held(tenant, incident["party"], incident["on"], wanted))
        self._incidents.setdefault(tenant, {})[incident["incident_id"]] = incident
        return {"incident": incident}

    def _told(self, tenant: str, said: Row) -> Row:
        found = list(self._incidents.get(tenant, {}).values())
        if said.get("party") is not None:
            party = text(said["party"], "party")
            found = [incident for incident in found if same(incident["party"], party)]
        if said.get("incident_id") is not None:
            wanted = text(said["incident_id"], "incident_id")
            found = [incident for incident in found if incident["incident_id"] == wanted]
            if not found:
                raise ValueError(f"there is no incident {wanted!r} here")
        return {"incidents": found, "count": len(found)}
