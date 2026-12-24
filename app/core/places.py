"""Where a file or a folder is, is never a request's to say.

A block names its fields of that kind once, in its class: ``places = {"file_path": "what can be sent instead", ...}``. Its own
``one_call`` takes them beside the input only. Through the Store's API both places of a call come from the request; so here,
for every key but the operator's, a path in either of them is refused, whatever block is asked and however deep it stands
(the steps of a workflow name blocks of their own).

One path is let through: that of a file the same key has uploaded. The server has written down whose it is, so it is the
server that says it. It is handed on beside the input, as a ``pathlib.Path``, which no request can send: code of the Store
that opens a file for a block says it in the same way.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from app.core.one_call import names_a_place, plain_name

#: Fields that name a place in any block, also in one that does not say so itself.
GENERAL = ("file_path", "image_path", "photo_path", "pdf_path", "docx_path", "xlsx_path", "csv_path", "ifc_file", "folder_path", "output_path", "out_dir",
           "store_path", "store_dir", "database_url")


class NotTheRequests(ValueError):
    """The request names a file or a folder. The message says which field, and what can be sent instead."""


def places_of(block_class: Any) -> Dict[str, str]:
    return dict(getattr(block_class, "places", None) or {})


# ── whose upload it is ────────────────────────────────────────────────────────
def _record() -> Path:
    return Path(os.getenv("DATA_DIR", "./data")) / "uploads.db"


def _one_way(path: Any) -> str:
    return os.path.normcase(os.path.realpath(path))


def remember_upload(path: Any, customer: str) -> None:
    """The server has saved this file for this customer."""
    with closing(sqlite3.connect(_record(), timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS uploads (path TEXT PRIMARY KEY, customer TEXT NOT NULL)")
        db.execute("INSERT OR REPLACE INTO uploads VALUES (?, ?)", (_one_way(path), customer))


def own_upload(path: Any, customer: str) -> Optional[Path]:
    """The file, when this customer has uploaded it; None for every other path."""
    record = _record()
    if not isinstance(path, str) or not path.strip() or "\0" in path or not record.is_file():
        return None
    try:
        with closing(sqlite3.connect(record, timeout=10)) as db:
            found = db.execute("SELECT 1 FROM uploads WHERE path = ? AND customer = ?", (_one_way(path), customer)).fetchone()
    except (sqlite3.Error, OSError, ValueError):
        return None
    return Path(path) if found else None


# ── the door ─────────────────────────────────────────────────────────────────
def admit(block_class: Any, input_data: Any, params: Optional[Dict[str, Any]], customer: str, operator: bool) -> Tuple[Any, Dict[str, Any]]:
    """``(input, params)`` as the block is given them, or ``NotTheRequests``."""
    own = places_of(block_class)
    params = dict(params or {})
    if isinstance(input_data, str) and "text" in own and not operator:
        _refuse_unless_own("input", input_data, own, own["text"], customer)
    if isinstance(input_data, str) and "text" in own and (mine := own_upload(input_data, customer)):
        return None, {**params, "file_path": mine}
    if isinstance(input_data, Mapping) and own:
        input_data = dict(input_data)
        for name in [n for n in input_data if plain_name(n) in own]:
            if mine := own_upload(input_data[name], customer):
                input_data.pop(name)
                params.setdefault(name, mine)
    if own:
        for name in [n for n in params if plain_name(n) in own]:
            params[name] = own_upload(params[name], customer) or params[name]
    if not operator:
        for words in (input_data, params):
            _look(words, own, customer)
    return input_data, params


def _look(value: Any, own: Mapping[str, str], customer: str) -> None:
    """Every field that names a place, in all that was sent."""
    if isinstance(value, Mapping):
        for name, part in value.items():
            plain = plain_name(name)
            if plain in own or plain in GENERAL:
                _refuse_unless_own(name, part, own, own.get(plain, ""), customer)
            _look(part, {} if plain in ("steps", "params", "input") else own, customer)
    elif isinstance(value, (list, tuple)):
        for part in value:
            _look(part, own, customer)


def _refuse_unless_own(name: Any, value: Any, own: Mapping[str, str], instead: str, customer: str) -> None:
    parts = value if isinstance(value, (list, tuple)) else [value]
    for part in parts:
        if isinstance(part, str) and (part.strip().lower().startswith(("http://", "https://")) and plain_name(name) not in own or own_upload(part, customer)):
            continue  # an address elsewhere is no place here; the block itself says whether it fetches it
        if wrong := names_a_place(part, dict.fromkeys((*own, *GENERAL), "")):
            raise NotTheRequests(f"{str(name)[:60]} {wrong}{instead}. A file that was uploaded with the same key can be named by the file_path that /upload gave")
