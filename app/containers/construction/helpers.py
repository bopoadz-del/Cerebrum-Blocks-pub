"""Shared helpers for the construction container package."""

import re
from datetime import datetime
from typing import Any, Dict, Optional, Tuple


def one_call(inside: Any, beside: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    """Every field of a call once, from the input and from what the program says beside it, and why it is refused.

    The input may be what a request sent. So a field that both places give has to be the same in both; an empty one
    (None) is not given.
    """
    inside = {k: v for k, v in inside.items() if v is not None} if isinstance(inside, dict) else {}
    beside = {k: v for k, v in beside.items() if v is not None} if isinstance(beside, dict) else {}
    for name in inside:
        if name in beside and (type(inside[name]) is not type(beside[name]) or inside[name] != beside[name]):
            return {**inside, **beside}, f"{name} is given twice, in the input and beside it, and they differ"
    return {**inside, **beside}, None


#: What the container's own call says of itself; no block of it is told.
_OWN_WORDS = ("action", "tenant_id", "user_id", "_namespace")


def handed_on(block: Any, input_data: Any, params: Any) -> Tuple[Any, Dict[str, Any]]:
    """The container's call as one of its blocks is given it: without the container's own action, and without a project's id
    where the block has no use for one. A field the block does not know goes with the rest, and the block refuses it by name."""
    own = _OWN_WORDS if "project_id" in (getattr(block, "takes", None) or ("project_id",)) else (*_OWN_WORDS, "project_id")
    without = lambda fields: {k: v for k, v in fields.items() if k not in own}
    return without(input_data) if isinstance(input_data, dict) else input_data, without(params or {})


#: Names under which a block is given its file or its text; the container says that one itself.
_SOURCES = ("file_path", "file", "bytes", "path", "text", "input", "url")


def for_block(block: Any, fields: Dict[str, Any]) -> Dict[str, Any]:
    """Of an analysis' own fields, the settings that the block it asks has. ``ifc_file`` or a list of models is this container's,
    and which file the block reads is said beside these."""
    takes = getattr(block, "takes", None)
    return dict(fields) if takes is None else {k: v for k, v in fields.items() if k in takes and k not in ("action", *_SOURCES)}


def _safe_float(value: Any, default: float = 0.0) -> float:
    """Convert anything to a float without crashing on bad input.

    The audit flagged several _safe_float(p.get(...)) sites that crash with
    ValueError when the user passes a string like "10%" or "1,200" or None.
    This swallows those cases and returns `default` instead.
    """
    if value is None or value == "":
        return default
    try:
        if isinstance(value, str):
            value = value.replace(",", "").replace("%", "").strip()
            if not value:
                return default
        return float(value)
    except (ValueError, TypeError):
        return default


def _parse_money_str(value: Any) -> Optional[float]:
    """Parse a money string handling US (1,234,567.89) and EU (1.234.567,89)
    thousands/decimal conventions. Returns None if unparseable.

    Heuristics for ambiguous cases (single separator, no other):
    - followed by exactly 3 digits → thousands separator ("500.000" → 500000)
    - followed by 1-2 or 4+ digits → decimal separator ("1.5", "1.2345")
    Multiple occurrences of one separator → all thousands ("1.234.567" → 1234567).
    """
    if value is None:
        return None
    s = re.sub(r"[^0-9,.\-]", "", str(value))
    if not s or s in ("-", ".", ","):
        return None

    has_comma = "," in s
    has_period = "." in s

    if has_comma and has_period:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif has_comma:
        if s.count(",") > 1:
            s = s.replace(",", "")
        else:
            after = s.split(",")[-1]
            s = s.replace(",", "") if len(after) == 3 else s.replace(",", ".")
    elif has_period:
        if s.count(".") > 1:
            s = s.replace(".", "")
        else:
            after = s.split(".")[-1]
            if len(after) == 3:
                s = s.replace(".", "")

    try:
        return float(s)
    except ValueError:
        return None


def _safe_iso_date(value: Any) -> Optional[datetime]:
    """Parse a date string tolerating common AEC formats.

    Handles: ISO 8601 (with/without Z), `YYYY-MM-DD`, `DD/MM/YYYY`,
    `MM/DD/YYYY`, Primavera's date strings. Returns None on failure
    instead of crashing — the audit flagged datetime.fromisoformat()
    blowing up on legitimate non-ISO inputs.
    """
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    s = str(value).strip()
    # ISO 8601 with optional trailing Z
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        pass
    # Common alternates
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _unit_class(unit: str) -> str:
    """Map a unit string to a class used by the lookup unit-class guard.

    Audit I9: a count-class item ('ea') must not inherit a volumetric rate.
    Empty/unknown units return the stripped token so only like-with-like match.
    """
    u = (unit or "").lower().strip()
    if u in {"m3", "cu m", "cubic meter", "cubic metre", "m³"}:
        return "volume"
    if u in {"m2", "sq m", "square meter", "square metre", "m²"}:
        return "area"
    if u in {"kg", "kilogram", "tonne", "tonnes", "t", "ton"}:
        return "weight"
    if u in {"lm", "m", "linear meter", "linear metre", "rm"}:
        return "length"
    if u in {"ea", "no", "nr", "each", "item", "unit"}:
        return "count"
    return u
