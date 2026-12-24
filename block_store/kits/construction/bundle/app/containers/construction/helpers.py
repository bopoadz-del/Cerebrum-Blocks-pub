"""Shared helpers for the construction container package."""

import calendar
import functools
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from app.core.one_call import NotOneCall, names_a_place, plain_name
from app.core.one_call import one_call as shared_call


_TEXT = "; send the text itself as extracted_text instead"
#: The fields of the container that name a file: only the program says them, beside the input, and what can be sent instead.
PLACES = {"file_path": _TEXT, "contract_file": "", "schedule_file": "", "baseline_file": "", "updated_file": "", "spec_file": "", "design_file": "", "as_built_file": "",
          "ifc_file": "", "bim_file": "", "discipline_models": "", "photos": "", "voice_files": "", "path": "", "pdf_path": _TEXT, "docx_path": _TEXT, "xlsx_path": "",
          "output_path": "", "overwrite": "", "system_prompt_file": "; send system_prompt instead"}


def one_call(inside: Any, beside: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    """Every field of a call once, from the input and from what the program says beside it, and why it is refused: by the
    rule every block has, ``app.core.one_call``. A path comes back as text."""
    inside, beside = (place if isinstance(place, dict) else {} for place in (inside, beside))
    models = next((v for k, v in inside.items() if plain_name(k) == "discipline_models"), None)
    if isinstance(models, dict) and (wrong := names_a_place(list(models.values()), PLACES)):  # by discipline: each value is a file
        return {}, f"discipline_models {wrong}"
    try:
        said = shared_call(inside, beside, places=PLACES)
    except NotOneCall as exc:
        return {}, str(exc)
    return {k: _as_text(v) if k in PLACES else v for k, v in said.items()}, None


class GivenPath(str):
    """A path the program gave, as text: every action reads it as text, and it is known for the program's when one action
    of the container asks another. Text that a request sent is never one."""

    def __fspath__(self) -> str:
        return str(self)


def _as_text(value: Any) -> Any:
    if isinstance(value, (str, os.PathLike)):  # one_call has let it through, so the program said it
        return GivenPath(os.fspath(value))
    if isinstance(value, (list, tuple)):
        return [_as_text(v) for v in value]
    return {k: _as_text(v) for k, v in value.items()} if isinstance(value, dict) else value


def as_the_program(block: Any, fields: Dict[str, Any]) -> Dict[str, Any]:
    """Paths as a block takes them from the Store's own code: a ``pathlib.Path``, which no request can send."""
    places = getattr(block, "places", None) or {}
    return {k: Path(v) if k in places and isinstance(v, str) and v.strip() and k in PLACES else v for k, v in fields.items()}


#: What the container's own call says of itself; no block of it is told.
_OWN_WORDS = ("action", "tenant_id", "user_id", "_namespace")


def handed_on(block: Any, input_data: Any, params: Any) -> Tuple[Any, Dict[str, Any]]:
    """The container's call as one of its blocks is given it: without the container's own action, and without a project's id
    where the block has no use for one. A field the block does not know goes with the rest, and the block refuses it by name."""
    own = _OWN_WORDS if "project_id" in (getattr(block, "takes", None) or ("project_id",)) else (*_OWN_WORDS, "project_id")
    without = lambda fields: as_the_program(block, {k: v for k, v in fields.items() if k not in own})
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


def needs(*groups: Tuple[str, ...], say: str, empty: bool = False) -> Callable[..., Any]:
    """An action that gives nothing for nothing: of each group one field must be given, in the input or beside it, or the
    action is refused with what is missing. ``empty``: a list that was looked through and holds nothing is an answer too."""
    def given(value: Any) -> bool:
        return value is not None and (empty or not (isinstance(value, (str, list, tuple, dict)) and not (value.strip() if isinstance(value, str) else value)))

    def of(action: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(action)
        async def asked(self: Any, input_data: Any, params: Any = None) -> Dict[str, Any]:
            places = [place for place in (params, input_data) if isinstance(place, dict)]
            missing = [group for group in groups if not any(given(place.get(name)) for place in places for name in group)]
            if missing:
                return {"status": "error", "action": action.__name__, "needs": [" or ".join(group) for group in missing], "error": say}
            return await action(self, input_data, params if params is not None else {})
        return asked
    return of


def months_after(day: datetime, months: int) -> datetime:
    """The same day of the month so many calendar months later; the last one where that month is shorter."""
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return day.replace(year=year, month=month + 1, day=min(day.day, calendar.monthrange(year, month + 1)[1]))
