"""Deterministic FinanceOps reconciliation engine."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List

from app.core.finance_ops import DEFAULT_TOLERANCE, canonical_field, group_decimal_sum, is_missing, money_str, stable_digest, to_decimal
from app.core.typed_block import TypedBlock
from app.core.http_errors import error_kind


def field_of(record: Dict[str, Any], field: str) -> Any:
    """A record's field under its own name or under another name of the same field (``currency_code`` for ``currency``)."""
    found = {str(record[k]).strip(): record[k] for k in record if (k == field or canonical_field(k) == canonical_field(field)) and not is_missing(record[k])}
    if len(found) > 1:
        raise ValueError(f"a record gives {field} twice, as {' and '.join(sorted(found))}")
    value = next(iter(found.values()), None)
    return str(value).strip().upper() if value is not None and canonical_field(field) == "currency" else value


def _rows(records: List[Any], side: str, group_by: List[str], amount_field: str) -> List[Dict[str, Any]]:
    """What is compared of each record. One with no amount is named, not counted as nothing."""
    rows = []
    for i, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"{side}[{i}] is no record")
        row = {field: field_of(record, field) for field in group_by}
        if any(not is_missing(v) for v in row.values()) and is_missing(record.get(amount_field)):
            raise ValueError(f"{side}[{i}] has no {amount_field}")
        rows.append({**row, amount_field: record.get(amount_field) or 0, " currency": field_of(record, "currency") or ""})
    return rows


def _any_real_group(groups: Dict) -> bool:
    """True when at least one grouped key carries a non-empty field value.

    ``group_decimal_sum`` maps a record with none of the group_by fields to a
    single all-blank key, so a list of empty records yields exactly one such
    key. A side holds a real record only when some key part is non-empty.
    """
    return any(any(part for part in key) for key in groups)


class FinanceReconciliationBlock(TypedBlock):
    """Reconcile two finance datasets using exact Decimal aggregation."""

    name = "finance_reconciliation"
    version = "1.0.0"
    description = (
        "Compares two sets of finance records by group in exact decimals: matched, variances, on one side only. Amounts "
        "of two currencies are never added; each currency has its own totals. A record without an amount is refused, "
        "not counted as zero."
    )
    layer = 3
    tags = ["domain", "finance_ops", "reconciliation", "controls", "deterministic"]
    requires: List[str] = []
    input_schema = {"type": "object", "properties": {"left_records": {"type": "array"}, "right_records": {"type": "array"}, "group_by": {"type": "array"}, "tolerance": {"type": "string"}}}
    output_schema = {"type": "object", "properties": {"status": {"type": "string"}}, "required": ["status"]}
    accepted_input_types = ["JSON"]
    produced_output_types = ["FinanceReconciliationReport"]
    default_config = {"group_by": ["entity_id", "account_id", "period", "currency"], "amount_field": "amount", "tolerance": "0.01"}
    ui_schema = {"input": {"type": "json", "multiline": True}, "output": {"type": "json"}}
    one_call = True

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        answer = self._reconcile({**(input_data if isinstance(input_data, dict) else {}), **{k: v for k, v in (params or {}).items() if v is not None}})
        return {**answer, "success": False} if answer["status"] == "validation_error" else answer

    def _reconcile(self, data: Dict[str, Any]) -> Dict:
        left_records, right_records = data.get("left_records"), data.get("right_records")
        if not isinstance(left_records, list) or not isinstance(right_records, list):
            return {"status": "validation_error", "error": "left_records and right_records must both be arrays"}
        # Success on nothing is a refusal, never a reconciled result: with no
        # records on either side there is nothing to reconcile, and answering
        # "reconciled" would report a clean reconciliation of no data. One
        # empty side against a populated one is a real result (all left/right
        # only), so only both-empty is refused.
        if not left_records and not right_records:
            return {"status": "validation_error", "error": "no records to reconcile: left_records and right_records are both empty"}
        # An explicitly empty group_by is a malformed request, not a request to
        # use the configured default: only an absent group_by falls back.
        group_by = data["group_by"] if "group_by" in data else self.config.get("group_by")
        if not isinstance(group_by, list) or not group_by:
            return {"status": "validation_error", "error": "group_by must be a non-empty array"}
        amount_field = str(data.get("amount_field") or self.config.get("amount_field", "amount"))
        try:
            tolerance = to_decimal(data.get("tolerance", self.config.get("tolerance", DEFAULT_TOLERANCE)), "tolerance")
            if not tolerance.is_finite() or tolerance < 0:
                raise ValueError("tolerance must be zero or more")
            left_rows, right_rows = _rows(left_records, "left_records", group_by, amount_field), _rows(right_records, "right_records", group_by, amount_field)
            currencies = sorted({r[" currency"] for r in left_rows + right_rows})
            if len(currencies) > 1 and not any(canonical_field(g) == "currency" for g in group_by):
                raise ValueError(f"the records are in {', '.join(c or 'no currency said' for c in currencies)}; amounts of two currencies are not added: put currency in group_by")
            left = group_decimal_sum(left_rows, group_by, amount_field)
            right = group_decimal_sum(right_rows, group_by, amount_field)
            of_currency = {c: (group_decimal_sum([r for r in left_rows if r[" currency"] == c], [], amount_field).get((), Decimal("0")),
                               group_decimal_sum([r for r in right_rows if r[" currency"] == c], [], amount_field).get((), Decimal("0"))) for c in currencies}
        except ValueError as exc:
            return {"status": "validation_error", "error": str(exc), "error_kind": error_kind(exc)}
        # Records that carry none of the group_by fields (e.g. empty objects)
        # all collapse into a single blank key, so two such lists "reconcile"
        # with no real data — success on nothing by another shape. Refuse when
        # neither side holds a record with any group_by field present.
        if not _any_real_group(left) and not _any_real_group(right):
            return {"status": "validation_error", "error": "no records to reconcile: neither side holds a record with any of the group_by fields"}
        matched: List[Dict[str, Any]] = []
        variances: List[Dict[str, Any]] = []
        left_only: List[Dict[str, Any]] = []
        right_only: List[Dict[str, Any]] = []
        for key in sorted(set(left) | set(right)):
            left_value, right_value = left.get(key), right.get(key)
            key_object = {field: key[index] for index, field in enumerate(group_by)}
            if left_value is None:
                right_only.append({"key": key_object, "left_amount": money_str(0), "right_amount": money_str(right_value), "variance": money_str(-right_value)})
                continue
            if right_value is None:
                left_only.append({"key": key_object, "left_amount": money_str(left_value), "right_amount": money_str(0), "variance": money_str(left_value)})
                continue
            variance = left_value - right_value
            row = {"key": key_object, "left_amount": money_str(left_value), "right_amount": money_str(right_value), "variance": money_str(variance), "within_tolerance": abs(variance) <= tolerance}
            (matched if abs(variance) <= tolerance else variances).append(row)
        # A total is of one currency. Where there are several, each has its own.
        totals = [{"currency": c or None, "left_total": money_str(a), "right_total": money_str(b), "variance": money_str(a - b), "within_tolerance": abs(a - b) <= tolerance}
                  for c, (a, b) in of_currency.items()]
        control_totals = totals[0] if len(totals) == 1 else {"currency": None, "left_total": None, "right_total": None, "variance": None,
                                                             "within_tolerance": all(t["within_tolerance"] for t in totals), "by_currency": totals}
        exception_count = len(variances) + len(left_only) + len(right_only)
        evidence = {"group_by": group_by, "amount_field": amount_field, "tolerance": money_str(tolerance), "matched": matched, "variances": variances, "left_only": left_only, "right_only": right_only}
        return {
            "status": "success", "reconciliation_status": "reconciled" if not exception_count else "exceptions",
            "group_by": group_by, "amount_field": amount_field, "tolerance": money_str(tolerance),
            "summary": {"left_record_count": len(left_records), "right_record_count": len(right_records), "left_group_count": len(left), "right_group_count": len(right), "matched_group_count": len(matched), "variance_group_count": len(variances), "left_only_group_count": len(left_only), "right_only_group_count": len(right_only), "exception_count": exception_count},
            "control_totals": control_totals,
            **({"currency_not_said": True} if "" in currencies else {}),
            **evidence, "evidence_digest": stable_digest(evidence),
            "decision_policy": "exceptions_require_human_review",
        }
