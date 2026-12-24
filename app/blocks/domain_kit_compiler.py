"""Domain Kit Compiler — YAML-sheet semantics to block definitions with
generated failure-mode tests, ported from <private-repo>
``domain-kits/compiler/engine.py``.

The donor's YAML/pydantic layers are not ported; the store block accepts
the same sheet structure as JSON. Ported as-is: slugging, sheet
validation (domain required), table-to-lookup-block conversion, and
failure-mode test skeletons per generated block.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List

from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "domain_kit_compiler", "status": status, "result": result, "error": error, "detail": detail}


def _slug(value: Any) -> str:
    """The name in small letters, words parted by _. Letters of every script stay, so a name
    is never lost; one that holds no letter and no digit makes no id and is refused."""
    if value is None or isinstance(value, (dict, list, bool)):
        raise ValueError("there is no name to make an id of")
    text = unicodedata.normalize("NFKC", str(value)).strip().lower()
    cleaned = "".join(c if c.isalnum() or unicodedata.category(c).startswith("M") else "_" for c in text)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        raise ValueError(f"{str(value)[:40]!r} holds no letter and no digit to make an id of")
    return cleaned


def _load_sheet(data: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("domain sheet must be a mapping")
    if not str(data.get("domain", "")).strip():
        raise ValueError("domain sheet requires a non-empty 'domain' field")
    return data


def _block_from_table(domain: str, table: Any, number: int) -> Dict[str, Any]:
    if not isinstance(table, dict) or not str(table.get("name") or "").strip():
        raise ValueError(f"table {number} has no name; no table is left out in silence")
    name = _slug(table["name"])
    block_id = f"{domain}_{name}_lookup"
    columns = table.get("columns") or []
    rows = table.get("rows")
    rows = [] if rows is None else rows
    if not isinstance(rows, list):
        raise ValueError(f"the rows of table {name!r} must be a list, not {type(rows).__name__}")
    names = [str(c["name"]) if isinstance(c, dict) and c.get("name") else c for c in columns] if isinstance(columns, list) else []
    if not names or not all(isinstance(n, str) and n.strip() for n in names):
        raise ValueError(f"table {name!r} needs columns, each with a name")
    lookup_key = table.get("lookup_key") or names[0]
    if lookup_key not in names:
        raise ValueError(f"table {name!r} has no column {str(lookup_key)[:60]!r} to look up by")
    return {
        "block_id": block_id,
        "table": name,
        "lookup_key": lookup_key,
        "columns": names,
        "row_count": len(rows),
        "failure_mode_test": (
            f"test_{block_id}_missing_lookup_key: "
            f"an absent '{lookup_key}' must refuse, never return a fabricated row"
        ),
    }


class DomainKitCompilerBlock(UniversalBlock):
    """Compile a domain sheet into block definitions + failure-mode tests."""

    name = "domain_kit_compiler"
    version = "1.0.0"
    description = (
        "Domain kit compiler ported from <private-repo> domain-kits/compiler/engine.py: "
        "sheet validation (domain required), slugging, table-to-lookup-block "
        "conversion, and the name and wording of a failure-mode test per generated block. "
        "It gives definitions, not files; a sheet without tables or a table without a name is refused."
    )
    layer = 3
    tags = ["domain-kit", "compiler", "<private-repo>"]
    requires = []

    default_config = {}

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "compile", "sheet": {"domain": "hr", "tables": [{"name": "grades", "columns": [{"name": "grade"}], "rows": []}]}}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    async def process(self, input_data, params=None):
        payload = one_call(input_data, params)
        action = str(payload.get("action", "compile")).lower()
        try:
            if action == "compile":
                sheet = _load_sheet(payload.get("sheet") or {})
                domain = _slug(sheet["domain"])
                tables = sheet.get("tables") or []
                if not isinstance(tables, list) or not tables:
                    raise ValueError("the sheet has no tables: there is nothing to compile")
                blocks = [_block_from_table(domain, t, n) for n, t in enumerate(tables, 1)]
                ids = [b["block_id"] for b in blocks]
                twice = sorted({i for i in ids if ids.count(i) > 1})
                if twice:
                    raise ValueError(f"two tables would make the same block: {', '.join(twice)}")
                return _envelope("ok", {"domain": domain, "blocks": blocks, "count": len(blocks)})
            if action == "slug":
                return _envelope("ok", {"slug": _slug(payload.get("value"))})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["compile", "slug"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        """This block's own envelope, with the shared base around the call."""
        answer = (await super().execute(input_data, params))["result"]
        if isinstance(answer, dict) and "block_id" in answer:
            return answer
        why = answer if isinstance(answer, dict) else {}
        return _envelope("error", error=str(why.get("error") or "the call failed"), detail={"kind": why.get("error_kind")})
