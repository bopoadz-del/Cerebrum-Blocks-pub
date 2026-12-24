"""Money records - rows of money taken in from a sheet, a file or a list, and kept so that each figure can be traced to its row.

A batch keeps its rows as they came. Each row is taken, refused with its reasons, left out as the caller said, or known
already; a record names its batch and its row. What a column means is said by the caller in ``field_map``: a heading that is
itself the name of a field here counts as said, any other name is only a hint in the answer. Amounts are exact, in the
decimals of their currency. An amount in another currency than the books' is converted only with a rate that was stated, with
its source and its date, and both amounts are kept. The same record is counted once; ``rerun`` and ``replaces`` put a batch's
new records in the place of its own. The checks give findings with their rows. They give no score and no verdict: what a
finding means for the month is for whoever reads it.

Ported and rebuilt: the import as saved, traceable records, and the conversion only with a stated rate.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from app.core.http_errors import error_kind
from app.core.money_rows import (
    ORDERS, amount_of, converted, currency_of, date_of, nothing, number_of, period_of, plain, text_of, written,
)
from app.core.one_call import one_call
from app.core.product_says import in_folder, product_source, terms
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

#: The fields a heading may name by itself. A caller's field_map may name others of his own.
OWN = ("record_id", "journal", "date", "period", "entity_id", "account_id", "currency", "amount", "debit", "credit", "rate", "rate_date",
       "rate_source", "description", "reference", "counterparty_id", "project_id", "cost_center_id", "department_id", "vendor_id", "customer_id",
       "contract_id", "scenario", "version")
AMOUNTS = ("amount", "debit", "credit")
#: What the block itself writes in a record.
WRITTEN = ("ref", "batch_id", "row", "source", "kind", "books_amount", "books_currency")
#: What a heading of another name often means. Only told in the answer, never acted on.
OFTEN = {
    "id": "record_id", "line_id": "record_id", "row_id": "record_id", "transaction_id": "record_id", "voucher": "journal", "voucher_id": "journal",
    "journal_id": "journal", "document_number": "journal", "posting_date": "date", "transaction_date": "date", "value_date": "date",
    "fiscal_period": "period", "month": "period", "company": "entity_id", "legal_entity": "entity_id", "entity": "entity_id", "account": "account_id",
    "gl_account": "account_id", "account_code": "account_id", "currency_code": "currency", "ccy": "currency", "value": "amount", "net_amount": "amount",
    "dr": "debit", "cr": "credit", "exchange_rate": "rate", "fx_rate": "rate", "narration": "description", "memo": "description",
    "cheque_number": "reference", "ref": "reference", "project": "project_id", "cost_center": "cost_center_id", "cost_centre": "cost_center_id",
    "department": "department_id", "vendor": "vendor_id", "supplier": "vendor_id", "customer": "customer_id", "contract": "contract_id",
    "budget_version": "version",
}
#: How a batch's rows are read; kept with the batch, so a rerun reads them the same way unless it says otherwise.
SETTINGS = ("field_map", "fill", "value_map", "id_fields", "required", "leave_out", "decimal_sign", "date_order", "scale",
            "books_currency", "entity_currencies", "rates")
CHECKS = ("required", "unique", "lists", "journals")
CONVERSION = ("books_amount", "books_currency", "rate", "rate_date", "rate_source")


def _key(heading: Any) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(heading).strip())
    return re.sub(r"\W+", "_", text).strip("_").lower()


def _cell(value: Any) -> Any:
    """A cell as it came, in a form that can be written down."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else str(value)
    if isinstance(value, datetime):
        return value.date().isoformat() if (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0) else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _cell(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_cell(v) for v in value]
    return str(value)


def _print(what: Any) -> str:
    return hashlib.sha256(json.dumps(what, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _row_print(cells: Mapping[str, Any]) -> str:
    """The same row, whether a sheet or a text file held it: 5, 5.0 and "5.00" are one figure, an empty cell is none."""
    said = {}
    for heading, value in cells.items():
        if nothing(value):
            continue
        text = str(value).strip()
        if re.fullmatch(r"-?[0-9]{1,17}(\.[0-9]+)?", text) and not re.match(r"-?0[0-9]", text):
            text = format(plain(Decimal(text)).normalize(), "f")
        said[_key(heading) or str(heading)] = text
    return _print(said)


def _some(found: List[Any], most: int) -> Dict[str, Any]:
    """A list that says how long it is, also where only its first entries are shown."""
    return {"count": len(found), "shown": found[:most], **({"not_shown": len(found) - most} if len(found) > most else {})}


def _object(f: Mapping[str, Any], name: str) -> Dict[str, Any]:
    value = f.get(name)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    return {str(k): v for k, v in value.items() if not nothing(v)}


def _names(value: Any, name: str) -> List[str]:
    if value is None:
        return []
    value = [value] if isinstance(value, str) else value
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and _key(v) for v in value):
        raise ValueError(f"{name} must be a list of field names")
    return list(dict.fromkeys(_key(v) for v in value))


def _whole(value: Any, name: str, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(f"{name} must be a whole number from {least} up")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def totals(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each currency by itself, and beside them the sums in the currency of the books where there is one."""
    out = []
    for field, unit in (("amount", "currency"), ("books_amount", "books_currency")):
        sums: Dict[str, Tuple[int, Decimal]] = {}
        for record in records:
            if unit in record:
                count, total = sums.get(record[unit], (0, Decimal(0)))
                sums[record[unit]] = (count + 1, total + Decimal(record[field]))
        out += [{"of": field, "currency": code, "records": count, "total": written(total)} for code, (count, total) in sorted(sums.items())]
    return out


class MoneyRecordsBlock(UniversalBlock):
    """Rows of money into records that are kept, each traced to its batch and row."""

    name = "money_records"
    version = "1.0.0"
    description = (
        "Takes rows of money (a ledger, a budget, costs, sales, a bank statement) from a CSV or XLSX file or a list into records that "
        "are kept: the batch, its rows as they came, each refused row with its reasons, each record with its batch and row. The caller "
        "says what the columns mean (field_map); debit and credit are read with empty cells; amounts are exact in the decimals of their "
        "currency; another currency is converted only with a stated rate, its source and date, and both amounts are kept. The same "
        "record counts once, a rerun replaces its own. Checks for missing, repeated and unlisted values and for journals that do not "
        "balance name the rows and give no score. One customer (tenant_id) never sees another's records."
    )
    layer = 3
    tags = ["domain", "finance", "ledger", "import", "records", "deterministic"]
    requires: List[str] = []
    author = "Cerebrum Team"
    #: max_rows and max_file_mb are the program's to set; so may be tenant_id, files_dir, store_path and any of SETTINGS.
    default_config: Dict[str, Any] = {"max_rows": 20000, "max_file_mb": 20}
    OPERATIONS = ("columns", "read", "take", "rerun", "withdraw", "records", "trace", "batches", "rows_left_out", "check")
    TAKES_FIELDS = ("operation", "tenant_id", "source", "kind", "file_path", "files_dir", "sheet", "heading_row", "delimiter", "encoding", "rows",
                    "field_map", "fill", "value_map", "id_fields", "required", "leave_out", "decimal_sign", "date_order", "scale", "books_currency",
                    "entity_currencies", "rates", "replaces", "batch_id", "person", "reason", "where", "ref", "unique", "lists", "journals",
                    "tolerance", "limit", "offset")
    TERMS = ("tenant_id", *SETTINGS)
    keeps = ("_batches", "_records")
    ui_schema = {
        "input": {"type": "json", "multiline": True, "placeholder": '{"operation": "columns", "file_path": "ledger.csv"}'},
        "output": {"type": "json"},
        "input_fields": [
            {"name": "tenant_id", "type": "string", "label": "Whose records these are; said by the program. Needed wherever records are kept or read"},
            {"name": "source", "type": "string", "label": "The system the rows come from, the same word every time: a record counts once for each source and kind"},
            {"name": "kind", "type": "string", "label": "What the rows are, in the caller's own word, such as ledger, budget or bank"},
            {"name": "file_path", "type": "string", "label": "A .csv or .xlsx file in the program's folder"},
            {"name": "files_dir", "type": "string", "label": "The folder files are opened in; the program's to say, beside the input"},
            {"name": "sheet", "type": "string", "label": "The sheet of a workbook; needed where several have rows"},
            {"name": "heading_row", "type": "integer", "label": "The row that holds the headings, 1 unless said"},
            {"name": "delimiter", "type": "string", "label": "What parts the cells of a .csv, a comma unless said"},
            {"name": "encoding", "type": "string", "label": "How the letters of a .csv are written, UTF-8 unless said"},
            {"name": "rows", "type": "array", "label": "Rows given as objects of heading and cell, in place of a file"},
            {"name": "field_map", "type": "object", "label": "Column heading to field: {\"Net\": \"amount\"}. A heading that is a field's own name needs no entry"},
            {"name": "fill", "type": "object", "label": "Field to value, for rows that do not say it: {\"currency\": \"AED\"}"},
            {"name": "value_map", "type": "object", "label": "Field to {code in the file: your code}; a row whose code has no entry is refused"},
            {"name": "id_fields", "type": "array", "label": "The fields that together name one record, record_id unless said"},
            {"name": "required", "type": "array", "label": "Fields a row must have beside its amount and currency; for check, the fields looked for"},
            {"name": "leave_out", "type": "object", "label": "Row number to reason, for rows that are no records, such as a total line"},
            {"name": "decimal_sign", "type": "string", "label": "What stands before the decimals, a point unless said", "options": [".", ","]},
            {"name": "date_order", "type": "string", "label": "The order of a date written in figures", "options": list(ORDERS)},
            {"name": "scale", "type": "number", "label": "What the amounts are counted in: 1000 where the file says thousands"},
            {"name": "books_currency", "type": "string", "label": "The currency of the books; an amount in another one needs a stated rate"},
            {"name": "entity_currencies", "type": "object", "label": "Company to the currency of its books, where they differ"},
            {"name": "rates", "type": "array", "label": "Stated rates: {from, to, rate, source, date or period}; 1 of from is rate of to"},
            {"name": "replaces", "type": "string", "label": "The batch whose records this one takes the place of"},
            {"name": "batch_id", "type": "string", "label": "One batch"},
            {"name": "person", "type": "string", "label": "Who withdraws a batch"},
            {"name": "reason", "type": "string", "label": "Why a batch is withdrawn"},
            {"name": "where", "type": "object", "label": "Field to the value, or the values, the records must have"},
            {"name": "ref", "type": "string", "label": "The record or row to trace, as an answer names it"},
            {"name": "unique", "type": "array", "label": "Check: fields that no two records may share together"},
            {"name": "lists", "type": "object", "label": "Check: field to the values there are"},
            {"name": "journals", "type": "boolean", "label": "Check: whether each journal adds to zero"},
            {"name": "tolerance", "type": "number", "label": "Check: what a journal may differ from zero, nothing unless said"},
            {"name": "limit", "type": "integer", "label": "How many entries of a list are shown, 200 unless said"},
            {"name": "offset", "type": "integer", "label": "How many entries are passed over first"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        # The rows and the records of a batch are each one text, so that a call which needs few of them reads no more.
        self._batches: Dict[str, Dict[str, Dict[str, Any]]] = {}  # tenant -> batch_id -> batch, its rows as JSON
        self._records: Dict[str, Dict[str, str]] = {}  # tenant -> batch_id -> {ref: {key, says, record}} as JSON

    @only_what_is_said(keep=("rows",))
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        operation = None
        try:
            beside = {k: v for k, v in (params or {}).items() if k != "input" and not nothing(v)}
            inside = {} if all(name in beside for name in input_data) else input_data  # called with its fields alone, both places are one
            f = one_call(inside, beside, self.TAKES_FIELDS, (("operation", "action"),), {"files_dir": ""})
            operation = f.get("operation")
            if operation not in self.OPERATIONS:
                raise ValueError(f"operation {str(operation)[:40]!r} is not known" if operation else "operation is required")
            for name in self.TERMS:
                f.update(terms(inside, beside, self.config, (name,)))
            answer = getattr(self, f"_do_{operation}")(f, beside)
        except (ValueError, OSError) as exc:
            return {"status": "error", "operation": operation, "error": str(exc), "error_kind": error_kind(exc),
                    **({} if operation in self.OPERATIONS else {"available_operations": list(self.OPERATIONS)})}
        return {"status": "success", "operation": operation, **answer}

    # -- the rows as they came ----------------------------------------------------

    def _sheet(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        """{headings, lines: [{row, cells, faults}], from, notes} of the file or the list."""
        ways = ("file_path", "rows")
        product_source({k: f.get(k) for k in ways}, {k: beside.get(k) for k in ways}, ways)
        if f.get("rows") is not None and f.get("file_path"):
            raise ValueError("rows and file_path are both given: one of them is the batch")
        if f.get("rows") is not None:
            return self._given(f["rows"])
        if not f.get("file_path"):
            raise ValueError("rows or file_path is required")
        path = Path(str(beside["file_path"]) if beside.get("file_path") else in_folder(f["file_path"], beside, self.config))
        if not path.is_file():
            raise ValueError(f"file not found: {path.name}")
        most = self.config.get("max_file_mb")
        if path.stat().st_size > float(most) * 1024 * 1024:
            raise ValueError(f"{path.name} is larger than {most} MB, the most one file may have here (max_file_mb)")
        at = _whole(f.get("heading_row", 1), "heading_row", 1)
        if path.suffix.lower() == ".csv":
            found = self._csv(path, at, f)
        elif path.suffix.lower() in (".xlsx", ".xlsm"):
            found = self._xlsx(path, at, f.get("sheet"))
        else:
            raise ValueError(f"{path.name} is no .csv or .xlsx file")
        if not found["lines"]:
            raise ValueError(f"{path.name} has no rows below row {at}")
        return {**found, "from": {"file": path.name, **found["from"], "heading_row": at}}

    def _given(self, rows: Any) -> Dict[str, Any]:
        if not isinstance(rows, (list, tuple)) or not rows:
            raise ValueError("rows must be a list of at least one row")
        self._not_too_many(len(rows))
        headings: Dict[str, None] = {}
        lines = []
        for number, row in enumerate(rows, 1):
            if not isinstance(row, Mapping):
                lines.append({"row": number, "cells": {"given": _cell(row)}, "faults": ["the row is no object of heading and cell"]})
                continue
            cells = {str(name).strip(): _cell(value) for name, value in row.items()}
            headings.update(dict.fromkeys(cells))
            lines.append({"row": number, "cells": cells, "faults": [] if any(not nothing(v) for v in cells.values()) else ["the row is empty"]})
        return {"headings": list(headings), "lines": lines, "from": {}, "notes": []}

    def _not_too_many(self, count: int) -> None:
        most = self.config.get("max_rows")
        if count > int(most):
            raise ValueError(f"there are more than {most} rows, the most one batch may have here (max_rows); take them in parts")

    @staticmethod
    def _headings(cells: List[Any]) -> Tuple[List[str], List[str]]:
        """A name for each column. One without a heading, or whose heading stands twice, is named by its place."""
        said = ["" if nothing(v) else str(_cell(v)).strip() for v in cells]
        while said and not said[-1]:
            said.pop()
        if not said:
            raise ValueError("the heading row is empty; say heading_row")
        alike = [_key(name) or name for name in said]
        names = [f"column {at}" if not name else f"{name} [column {at}]" if alike.count(alike[at - 1]) > 1 else name for at, name in enumerate(said, 1)]
        twice = sorted({name for at, name in enumerate(said) if name and alike.count(alike[at]) > 1})
        return names, [f"{', '.join(twice)} stands over more than one column; name the one that counts in field_map, with its place"] if twice else []

    @staticmethod
    def _line(number: int, headings: List[str], cells: List[Any]) -> Optional[Dict[str, Any]]:
        cells = list(cells)
        if all(nothing(v) for v in cells):
            return None
        while len(cells) > len(headings) and nothing(cells[-1]):
            cells.pop()
        faults = [f"has {len(cells)} cells under {len(headings)} headings"] if len(cells) > len(headings) else []
        names = headings + [f"column {at}" for at in range(len(headings) + 1, len(cells) + 1)]
        return {"row": number, "cells": {name: _cell(value) for name, value in zip(names, cells)}, "faults": faults}

    def _csv(self, path: Path, at: int, f: Mapping[str, Any]) -> Dict[str, Any]:
        parted, letters = f.get("delimiter", ","), str(f.get("encoding", "utf-8-sig"))
        if parted not in (",", ";", "\t", "|"):
            raise ValueError("delimiter must be a comma, a semicolon, a tab or a bar")
        headings, notes, lines, begins = None, [], [], 1
        try:
            with path.open("r", encoding=letters, newline="") as text:
                reader = csv.reader(text, delimiter=parted, strict=True)
                for cells in reader:
                    number, begins = begins, reader.line_num + 1
                    if number < at:
                        continue
                    if headings is None:
                        headings, notes = self._headings(cells)
                        other = next((mark for mark in ";\t|," if mark != parted and mark in headings[0]), None)
                        if len(headings) == 1 and other:
                            raise ValueError(f"the headings stand in one column and hold {other!r}: say delimiter")
                        continue
                    line = self._line(number, headings, cells)
                    if line:
                        if len(cells) < len(headings):
                            line["faults"].append(f"has {len(cells)} cells under {len(headings)} headings")
                        lines.append(line)
                        self._not_too_many(len(lines))
        except (UnicodeError, LookupError) as exc:
            raise ValueError(f"{path.name} is not written in {letters}: say encoding ({exc})") from None
        except csv.Error as exc:
            raise ValueError(f"{path.name} is no whole .csv: {exc}") from None
        if headings is None:
            raise ValueError(f"{path.name} has no row {at}")
        return {"headings": headings, "lines": lines, "from": {}, "notes": notes}

    def _xlsx(self, path: Path, at: int, wanted: Any) -> Dict[str, Any]:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise ValueError("openpyxl is needed to read a workbook and is not installed") from exc
        books: List[Any] = []

        def rows_of(book: Any, title: str) -> Any:
            book[title].reset_dimensions()  # what a file says of its own size can be wrong
            return book[title].iter_rows(values_only=True)

        try:
            for saved in (True, False):  # the saved results, and the formulas they came from
                books.append(load_workbook(path, read_only=True, data_only=saved))
            sheets = [s.title for s in books[0].worksheets]
            filled = [t for t in sheets if any(any(not nothing(v) for v in row) for row in rows_of(books[1], t))]
            if wanted is None and len(filled) != 1:
                raise ValueError(f"{path.name} has {len(filled) or 'no'} sheets with rows" + (f": {', '.join(filled)}. Say sheet" if filled else ""))
            title = filled[0] if wanted is None else next((t for t in sheets if t == str(wanted)), None)
            if title is None:
                raise ValueError(f"{path.name} has no sheet {str(wanted)[:60]!r}; it has {', '.join(sheets)}")
            headings, notes, lines = None, [], []
            for number, (cells, formulas) in enumerate(zip(rows_of(books[0], title), rows_of(books[1], title)), 1):
                if number < at:
                    continue
                if headings is None:
                    headings, notes = self._headings(list(cells))
                    continue
                unsaved = [i for i, (value, formula) in enumerate(zip(cells, formulas)) if value is None and formula is not None]
                line = self._line(number, headings, [str(getattr(formulas[i], "text", formulas[i])) if i in unsaved else value for i, value in enumerate(cells)])
                if line:
                    if unsaved:
                        line["faults"].append(f"{len(unsaved)} of its cells hold a formula whose result is not saved in the file; open it in a sheet program and save it")
                    lines.append(line)
                    self._not_too_many(len(lines))
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - a broken workbook breaks its reader in many ways; each is the file's fault
            raise ValueError(f"{path.name} cannot be read as a workbook: {type(exc).__name__} {exc}") from None
        finally:
            for book in books:
                book.close()
        if headings is None:
            raise ValueError(f"sheet {title} has no row {at}")
        others = [t for t in filled if t != title]
        return {"headings": headings, "lines": lines, "from": {"sheet": title},
                "notes": notes + ([f"only sheet {title} was read; not read: {', '.join(others)}"] if others else [])}

    # -- what a row says ------------------------------------------------------------

    @staticmethod
    def _columns_of(headings: List[str], field_map: Mapping[str, Any]) -> Tuple[Dict[str, str], List[Dict[str, str]]]:
        """Which column gives which field, and the columns that give none."""
        by_key: Dict[str, List[str]] = {}
        for name in headings:
            by_key.setdefault(_key(name), []).append(name)
        chosen: Dict[str, str] = {}
        for said, field in field_map.items():
            found = [said] if said in headings else by_key.get(_key(said), [])
            if len(found) != 1:
                raise ValueError(f"field_map names the column {said[:60]!r}, and " + ("several columns are called so" if found else "there is none")
                                 + f"; the columns are {', '.join(headings)[:600]}")
            if not field or field in WRITTEN:
                raise ValueError(f"field_map gives {said[:60]!r} the field {field!r}, which this block writes itself")
            if field in chosen.values():
                first = next(k for k, v in chosen.items() if v == field)
                raise ValueError(f"two columns are said to be {field}: {first} and {found[0]}. One field comes from one column")
            chosen[found[0]] = field
        for name in headings:
            key = _key(name)
            if name in chosen or key not in OWN or key in chosen.values():
                continue
            if len(by_key[key]) > 1:
                raise ValueError(f"the columns {' and '.join(by_key[key])} are both called {key}: say in field_map which one counts")
            chosen[name] = key
        spare = []
        for name in headings:
            if name not in chosen:
                key = _key(re.sub(r" \[column \d+\]$", "", name))
                might = key if key in OWN else OFTEN.get(key)
                spare.append({"column": name, **({"might_be": might} if might else {})})
        return chosen, spare

    def _settings(self, f: Mapping[str, Any]) -> Dict[str, Any]:
        """How the rows are to be read, checked once and written down with the batch."""
        fill = {_key(k): _cell(v) for k, v in _object(f, "fill").items()}
        if wrong := sorted(set(fill) & set(WRITTEN)):
            raise ValueError(f"fill cannot give {', '.join(wrong)}, which this block writes itself")
        value_map: Dict[str, Dict[str, str]] = {}
        for name, codes in _object(f, "value_map").items():
            field = _key(name)
            if field in (*AMOUNTS, "rate") or not isinstance(codes, Mapping) or not codes:
                raise ValueError("value_map must give for a field of codes or names an object {code in the file: your code}")
            value_map[field] = {text_of(k, field): text_of(v, field) for k, v in codes.items() if not nothing(v)}
        leave_out = {}
        for row, why in _object(f, "leave_out").items():
            if not re.fullmatch("[0-9]{1,9}", row.strip()):
                raise ValueError("leave_out must give row numbers, each with its reason")
            leave_out[str(int(row))] = text_of(why, "the reason of leave_out")
        if f.get("decimal_sign", ".") not in (".", ","):
            raise ValueError("decimal_sign must be a point or a comma")
        order = str(f["date_order"]).upper() if f.get("date_order") else None
        if order is not None and order not in ORDERS:
            raise ValueError(f"date_order must be one of {', '.join(ORDERS)}")
        scale = number_of(f.get("scale", 1), "scale")
        if scale < 1 or scale != int(scale):
            raise ValueError("scale must be a whole number from 1: 1000 where the file counts in thousands")
        rates = f.get("rates") or []
        if not isinstance(rates, (list, tuple)):
            raise ValueError("rates must be a list of {from, to, rate, source, date or period}")
        return {
            "field_map": {k: _key(text_of(v, "field_map")) for k, v in _object(f, "field_map").items()},
            "fill": fill, "value_map": value_map, "leave_out": leave_out,
            "id_fields": _names(f.get("id_fields"), "id_fields"), "required": _names(f.get("required"), "required"),
            "decimal_sign": f.get("decimal_sign", "."), "date_order": order, "scale": str(int(scale)),
            "books_currency": currency_of(f["books_currency"], "books_currency") if f.get("books_currency") else None,
            "entity_currencies": {k.strip(): currency_of(v, f"the currency of {k[:60]}") for k, v in _object(f, "entity_currencies").items()},
            "rates": [self._stated(rate, f"rates[{at}]", order) for at, rate in enumerate(rates)],
        }

    @staticmethod
    def _stated(rate: Any, name: str, order: Optional[str]) -> Dict[str, str]:
        if not isinstance(rate, Mapping):
            raise ValueError(f"{name} must be an object")
        lacks = [k for k in ("from", "to", "rate", "source") if nothing(rate.get(k))]
        if lacks or nothing(rate.get("date")) == nothing(rate.get("period")):
            raise ValueError(f"{name} must state " + (f"its {', '.join(lacks)}" if lacks else "its date or its period, one of the two"))
        if isinstance(rate["rate"], str) and "," in rate["rate"]:
            raise ValueError(f"{name} rate {rate['rate'][:40]!r} holds a comma, which some read as thousands and some as decimals; write it with a point")
        value = number_of(rate["rate"], f"{name} rate")
        if value <= 0:
            raise ValueError(f"{name} rate must be more than zero")
        when = {"period": period_of(rate["period"], f"{name} period")} if nothing(rate.get("date")) else {"date": date_of(rate["date"], f"{name} date", order)}
        return {"from": currency_of(rate["from"], f"{name} from"), "to": currency_of(rate["to"], f"{name} to"), "rate": format(value, "f"),
                "source": text_of(rate["source"], f"{name} source"), **when}

    def _read_row(self, cells: Mapping[str, Any], columns: Mapping[str, str], how: Mapping[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
        """The record a row makes, and every reason why it makes none."""
        said = {field: cells[name] for name, field in columns.items() if not nothing(cells.get(name))}
        said = {**{k: v for k, v in how["fill"].items() if k not in said}, **said}
        record: Dict[str, Any] = {}
        reasons: List[str] = []

        def put(field: str, read: Callable[..., Any], *with_: Any) -> None:
            try:
                record[field] = read(said[field], *with_)
            except ValueError as why:
                reasons.append(str(why))

        for field in said:
            if field in (*AMOUNTS, "rate"):
                continue
            if field == "currency":
                put(field, currency_of)
            elif field == "period":
                put(field, period_of)
            elif field in ("date", "rate_date"):
                put(field, date_of, field, how["date_order"])
            else:
                put(field, text_of, field)
            codes = how["value_map"].get(field)
            if codes is not None and field in record:
                if record[field] in codes:
                    record[field] = codes[record[field]]
                else:
                    reasons.append(f"{field} {record[field][:60]!r} has no entry in value_map")
        if "period" not in said and "date" in record:
            record["period"] = record["date"][:7]
        if "currency" not in said:
            reasons.append("no currency is said")
        if "currency" in record:
            for field in AMOUNTS:
                if field in said:
                    put(field, lambda value, name: written(amount_of(value, record["currency"], name, how["decimal_sign"], Decimal(how["scale"]))), field)
            sides = [side for side in ("debit", "credit") if side in said]
            if sides and all(side in record for side in sides):
                net = written(Decimal(record.get("debit", "0")) - Decimal(record.get("credit", "0")))
                if "amount" not in said:
                    record["amount"] = net
                elif "amount" in record and Decimal(record["amount"]) != Decimal(net):
                    reasons.append(f"amount says {record['amount']}, and debit less credit is {net}")
        if not any(field in said for field in AMOUNTS):
            reasons.append("no amount, debit or credit is said")
        lacks = [name for name in dict.fromkeys((*how["required"], *how["id_fields"])) if name not in said and name not in record]
        if lacks:
            reasons.append(f"{', '.join(lacks)} is not said")
        if "rate" in said:
            put("rate", self._rate, how["decimal_sign"])
        if not reasons:
            try:
                self._books(record, how)
            except ValueError as why:
                reasons.append(str(why))
        return record, reasons

    @staticmethod
    def _rate(value: Any, sign: str) -> str:
        rate = number_of(value, "rate", sign)
        if rate <= 0:
            raise ValueError("rate must be more than zero")
        return format(rate, "f")

    @staticmethod
    def _books(record: Dict[str, Any], how: Mapping[str, Any]) -> None:
        """The amount in the currency of the books, only by a rate that was stated with its source and its date."""
        company = record.get("entity_id")
        books = how["entity_currencies"].get(company) or how["books_currency"]
        if books is None:
            if how["entity_currencies"]:
                raise ValueError(f"the currency of the books of {'entity_id ' + repr(company[:60]) if company else 'a row without entity_id'} is not said")
            return
        code = record["currency"]
        if code == books:
            if "rate" in record and Decimal(record["rate"]) != 1:
                raise ValueError(f"a rate of {record['rate']} is stated for an amount that is in {books} already")
            record.update(books_amount=record["amount"], books_currency=books)
            return
        fitting = [r for r in how["rates"] if (r["from"], r["to"]) == (code, books)]
        listed = ([r for r in fitting if "date" in r and r["date"] == record.get("date")]
                  or [r for r in fitting if "period" in r and r["period"] == record.get("period")])
        if "rate" in record:
            lacks = [name for name in ("rate_source", "rate_date") if name not in record]
            if lacks:
                raise ValueError(f"the row's rate is stated without its {' and '.join(lacks)}")
            other = next((r["rate"] for r in listed if Decimal(r["rate"]) != Decimal(record["rate"])), None)
            if other:
                raise ValueError(f"the row states a rate of {record['rate']} and rates gives {other}: which one counts is for a person to say")
        else:
            if len({Decimal(r["rate"]) for r in listed}) != 1:
                raise ValueError(f"{code} is not converted to {books}: " + ("no rate is stated" if not listed else "different rates are stated")
                                 + f" for {record.get('date') or record.get('period') or 'a row without a date or period'}")
            record.update(rate=listed[0]["rate"], rate_source=listed[0]["source"], rate_date=listed[0].get("date") or listed[0]["period"])
        record.update(books_amount=written(converted(Decimal(record["amount"]), Decimal(record["rate"]), books)), books_currency=books)

    def _made(self, sheet: Dict[str, Any], how: Dict[str, Any]) -> Dict[str, Any]:
        """Every row with what it makes."""
        columns, spare = self._columns_of(sheet["headings"], how["field_map"])
        there = {str(line["row"]) for line in sheet["lines"]}
        if gone := sorted(set(how["leave_out"]) - there, key=int):
            raise ValueError(f"leave_out names row {', '.join(gone)}, which is no row with cells here")
        rows = []
        for line in sheet["lines"]:
            out = {"row": line["row"], "cells": line["cells"], "faults": line["faults"]}
            if str(line["row"]) in how["leave_out"]:
                rows.append({**out, "state": "left_out", "reasons": [how["leave_out"][str(line["row"])]]})
                continue
            record, reasons = ({}, []) if line["faults"] else self._read_row(line["cells"], columns, how)
            reasons = line["faults"] + reasons
            rows.append({**out, "state": "refused", "reasons": reasons} if reasons else {**out, "state": "taken", "reasons": [], "record": record})
        return {"rows": rows, "columns": columns, "spare": spare}

    @staticmethod
    def _settle(made: Dict[str, Any], how: Dict[str, Any], about: Mapping[str, Any], there: Mapping[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """The records of this batch that are not there yet. A known one stays as it is, and its row says which it is."""
        home = _print([about["source"].casefold(), about["kind"].casefold()])[:16]
        known = {kept["key"]: ref for ref, kept in there.items()}
        new: Dict[str, Dict[str, Any]] = {}
        seen: Dict[str, int] = {}
        for row in made["rows"]:
            record = row.pop("record", None)
            if record is None:
                continue
            ref = f"{about['batch_id']}:row:{row['row']}"
            says = _print({k: v for k, v in record.items() if k not in CONVERSION})
            names = how["id_fields"] or (["record_id"] if "record_id" in record else [])
            if names:
                key = f"{home}:{_print([[name, record[name]] for name in names])}"
            else:  # a row without an id is known by all it says; two such rows in one batch are two
                same = _row_print(row["cells"])
                seen[same] = seen.get(same, 0) + 1
                key = f"{home}:{same}#{seen[same]}"
            if key in known:
                before = (new.get(known[key]) or there.get(known[key]) or {}).get("says")
                if names and before != says:
                    row.update(state="refused", reasons=[f"{', '.join(f'{n} {record[n]}' for n in names)} is known as {known[key]} and says something else there"])
                else:
                    row.update(state="known_already", of=known[key])
                continue
            known[key] = ref
            new[ref] = {"key": key, "says": says, "record": {"ref": ref, "batch_id": about["batch_id"], "row": row["row"], "source": about["source"],
                                                             "kind": about["kind"], **record}}
        return new

    def _there(self, tenant: str, less: Any = None) -> Dict[str, Dict[str, Any]]:
        """The records a customer has, {ref: {key, says, record}}; without those of the batch ``less``."""
        return {ref: kept for batch_id, text in self._records.get(tenant, {}).items() if batch_id != less for ref, kept in json.loads(text).items()}

    # -- what is answered -------------------------------------------------------------

    @staticmethod
    def _need(f: Mapping[str, Any], *names: str) -> List[str]:
        lacks = [name for name in names if nothing(f.get(name))]
        if lacks:
            raise ValueError(f"{', '.join(lacks)} is required")
        return [text_of(f[name], name) for name in names]

    @staticmethod
    def _most(f: Mapping[str, Any]) -> int:
        return _whole(f.get("limit", 200), "limit", 1)

    @staticmethod
    def _answer(made: Dict[str, Any], how: Dict[str, Any], records: List[Dict[str, Any]], most: int, notes: List[str]) -> Dict[str, Any]:
        by = {state: [r for r in made["rows"] if r["state"] == state] for state in ("refused", "known_already", "left_out")}
        used = {**{k: v for k, v in how.items() if v and k not in ("field_map", "leave_out")}, "columns": made["columns"]}
        if {"debit", "credit"} & {*made["columns"].values(), *how["fill"]}:
            used["amount"] = "debit less credit"
        if any("rate" in r and "books_currency" not in r for r in records):
            notes = [*notes, "rows state a rate and no books_currency is said: nothing was converted"]
        return {
            "rows": len(made["rows"]), "taken": len(records), "complete": not by["refused"], "totals": totals(records),
            "refused": _some([{"row": r["row"], "reasons": r["reasons"], "cells": r["cells"]} for r in by["refused"]], most),
            "known_already": _some([{"row": r["row"], "of": r["of"]} for r in by["known_already"]], most),
            "left_out": _some([{"row": r["row"], "reasons": r["reasons"]} for r in by["left_out"]], most),
            "read_as": used, "columns_not_used": made["spare"], "notes": notes,
        }

    @staticmethod
    def _why_none(made: Dict[str, Any]) -> str:
        why = [f"row {r['row']}: {'; '.join(r['reasons'])}" for r in made["rows"] if r["reasons"]]
        return f"none of the {len(made['rows'])} rows makes a record: {' | '.join(why[:5])}" + (f" | and {len(why) - 5} more" if len(why) > 5 else "")

    def _summary(self, batch: Dict[str, Any], tenant: str) -> Dict[str, Any]:
        states = [r["state"] for r in json.loads(batch["rows"])]
        records = [k["record"] for k in json.loads(self._records.get(tenant, {}).get(batch["batch_id"], "{}")).values()]
        return {**{k: batch[k] for k in ("batch_id", "source", "kind", "state", "taken_at", "times")}, **batch["from"],
                **{k: batch[k] for k in ("replaced_by", "withdrawn") if k in batch}, "rows": len(states), "records": len(records),
                **{state: states.count(state) for state in ("refused", "known_already", "left_out")}, "totals": totals(records)}

    def _batch(self, tenant: str, batch_id: Any) -> Dict[str, Any]:
        batch = self._batches.get(tenant, {}).get(text_of(batch_id, "batch_id"))
        if batch is None:
            raise ValueError(f"there is no batch {str(batch_id)[:60]!r}")
        return batch

    def _batches_of(self, f: Mapping[str, Any], tenant: str) -> List[Dict[str, Any]]:
        if f.get("batch_id"):
            return [self._batch(tenant, f["batch_id"])]
        return [b for b in self._batches.get(tenant, {}).values()
                if all(f.get(name) is None or b[name].casefold() == text_of(f[name], name).casefold() for name in ("source", "kind"))]

    def _set_free(self, tenant: str) -> Dict[str, Any]:
        """The batches whose rows were passed over for a record that is gone now: such a row counts nowhere until its batch is run again."""
        there = self._there(tenant)
        waits = sorted({b["batch_id"] for b in self._batches[tenant].values() if b["state"] == "taken" for r in json.loads(b["rows"])
                        if r["state"] == "known_already" and r["of"] not in there})
        return {"rerun_these": waits, "rerun_why": "rows of theirs were passed over for records that are gone now, and count nowhere"} if waits else {}

    def _chosen(self, f: Mapping[str, Any], tenant: str) -> List[Dict[str, Any]]:
        records = [kept["record"] for kept in self._there(tenant).values()]
        if not records:
            raise ValueError("no records are kept for this tenant_id")
        plain_words = ("source", "kind", "currency", "books_currency")

        def as_said(name: str, value: Any) -> str:
            return str(value).casefold() if name in plain_words else str(value)

        wanted = {name: [as_said(name, text_of(f[name], name))] for name in ("batch_id", "source", "kind") if f.get(name)}
        for name, value in _object(f, "where").items():
            field = _key(name)
            if not any(field in r for r in records):
                raise ValueError(f"no record has a field {field}; the fields are {', '.join(sorted({k for r in records for k in r}))}")
            if field in wanted:
                raise ValueError(f"{field} is said twice, by itself and in where")
            wanted[field] = [as_said(field, text_of(v, field)) for v in (value if isinstance(value, (list, tuple)) else [value])]
        found = [r for r in records if all(name in r and as_said(name, r[name]) in values for name, values in wanted.items())]
        if not found:
            raise ValueError(f"none of the {len(records)} records has {'; '.join(k + ' ' + ' or '.join(v) for k, v in wanted.items())}"[:600])
        return found

    # -- operations ----------------------------------------------------------------------

    def _do_columns(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        """What the file or the list holds, before anything is taken."""
        sheet = self._sheet(f, beside)
        cells = [line["cells"] for line in sheet["lines"]]
        columns = []
        for name in sheet["headings"]:
            filled = [c[name] for c in cells if not nothing(c.get(name))]
            key = _key(re.sub(r" \[column \d+\]$", "", name))
            hint = {"field": key} if _key(name) in OWN else {"might_be": key if key in OWN else OFTEN[key]} if key in OWN or key in OFTEN else {}
            columns.append({"column": name, "filled": len(filled), "empty": len(cells) - len(filled), "first": filled[:3], **hint})
        return {
            **sheet["from"], "rows": len(cells), "columns": columns, "notes": sheet["notes"], "fields": list(OWN),
            "rows_with_faults": _some([{"row": line["row"], "reasons": line["faults"]} for line in sheet["lines"] if line["faults"]], self._most(f)),
            "next": "say in field_map which column is which field; might_be is only what such a heading often means",
        }

    def _do_read(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        """As take, and nothing is kept."""
        sheet, how = self._sheet(f, beside), self._settings(f)
        made = self._made(sheet, how)
        new = self._settle(made, how, {"batch_id": "not kept", "source": str(f.get("source", "")), "kind": str(f.get("kind", ""))}, {})
        if not new:
            raise ValueError(self._why_none(made))
        records = [kept["record"] for kept in new.values()]
        return {**sheet["from"], **self._answer(made, how, records, self._most(f), sheet["notes"]), "records": _some(records, self._most(f)), "saved": False}

    def _do_take(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        tenant, source, kind = self._need(f, "tenant_id", "source", "kind")
        batches, most = self._batches.get(tenant, {}), self._most(f)
        sheet, how = self._sheet(f, beside), self._settings(f)
        same = _print([source.casefold(), kind.casefold(), sheet["headings"], [[line["row"], line["cells"]] for line in sheet["lines"]]])
        old = self._batch(tenant, f["replaces"]) if f.get("replaces") else None
        if old and old["state"] != "taken":
            raise ValueError(f"{old['batch_id']} is {old['state']} already; it has no records to replace")
        again = next((b for b in batches.values() if b["state"] == "taken" and b["print"] == same and b is not old), None)
        if again:
            if again["how"] != how:
                raise ValueError(f"these rows are taken already as {again['batch_id']} and were read in another way: rerun {again['batch_id']} with what is new")
            return {"taken_already": True, "taken": 0, **self._summary(again, tenant)}
        about = {"batch_id": f"batch-{len(batches) + 1}", "source": source, "kind": kind}
        made = self._made(sheet, how)
        new = self._settle(made, how, about, self._there(tenant, old and old["batch_id"]))
        if not new and not any(r["state"] == "known_already" for r in made["rows"]):
            raise ValueError(self._why_none(made))
        self._batches.setdefault(tenant, {})[about["batch_id"]] = {
            **about, "state": "taken", "taken_at": _now(), "times": 1, "print": same, "how": how, "headings": sheet["headings"], "from": sheet["from"], "rows": json.dumps(made["rows"], ensure_ascii=False)}
        self._records.setdefault(tenant, {})[about["batch_id"]] = json.dumps(new, ensure_ascii=False)
        if old:
            old.update(state="replaced", replaced_by=about["batch_id"])
            del self._records[tenant][old["batch_id"]]
        return {**about, **sheet["from"], **({"replaces": old["batch_id"]} if old else {}),
                **self._answer(made, how, [k["record"] for k in new.values()], most, sheet["notes"]), **self._set_free(tenant)}

    def _do_rerun(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        """The kept rows of a batch read once more, with what is said now in the place of what was said then."""
        tenant, batch_id = self._need(f, "tenant_id", "batch_id")
        batch, most = self._batch(tenant, batch_id), self._most(f)
        if batch["state"] != "taken":
            raise ValueError(f"{batch_id} is {batch['state']}; only a batch whose records are there is run again")
        other = next((name for name in ("rows", "file_path", "source", "kind", "replaces") if f.get(name) is not None and f[name] != batch.get(name)), None)
        if other:
            raise ValueError(f"a rerun reads the rows that are kept, of the same source and kind; {other} is for take, with replaces")
        how = self._settings({**batch["how"], **{name: f[name] for name in SETTINGS if f.get(name) is not None}})
        made = self._made({"headings": batch["headings"], "lines": json.loads(batch["rows"])}, how)
        new = self._settle(made, how, batch, self._there(tenant, batch_id))
        if not new and not any(r["state"] == "known_already" for r in made["rows"]):
            raise ValueError(f"{self._why_none(made)}. The batch stays as it was")
        self._records[tenant][batch_id] = json.dumps(new, ensure_ascii=False)
        batch.update(how=how, rows=json.dumps(made["rows"], ensure_ascii=False), times=batch["times"] + 1, taken_at=_now())
        return {"batch_id": batch_id, "source": batch["source"], "kind": batch["kind"], **batch["from"], "times": batch["times"],
                **self._answer(made, how, [k["record"] for k in new.values()], most, []), **self._set_free(tenant)}

    def _do_withdraw(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        """The records of a batch leave; its rows stay, with who took them out and why."""
        tenant, batch_id, person, reason = self._need(f, "tenant_id", "batch_id", "person", "reason")
        batch = self._batch(tenant, batch_id)
        if batch["state"] != "taken":
            raise ValueError(f"{batch_id} is {batch['state']} already")
        gone = json.loads(self._records[tenant].pop(batch_id))
        batch.update(state="withdrawn", withdrawn={"person": person, "reason": reason, "at": _now()})
        return {"batch_id": batch_id, "records_taken_out": len(gone), "withdrawn": batch["withdrawn"],
                "rows_kept": len(json.loads(batch["rows"])), **self._set_free(tenant)}

    def _do_batches(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        tenant, = self._need(f, "tenant_id")
        return {"batches": _some([self._summary(b, tenant) for b in self._batches_of(f, tenant)], self._most(f))}

    def _do_rows_left_out(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        """Every row that made no record of its own, with its reasons and its cells."""
        tenant, = self._need(f, "tenant_id")
        rows = [{"ref": f"{b['batch_id']}:row:{r['row']}", **{k: r[k] for k in ("state", "reasons", "of", "cells") if k in r}}
                for b in self._batches_of(f, tenant) if b["state"] == "taken" or f.get("batch_id") for r in json.loads(b["rows"]) if r["state"] != "taken"]
        start, most = _whole(f.get("offset", 0), "offset", 0), self._most(f)
        return {"count": len(rows), "rows": rows[start:start + most], "offset": start, "more": len(rows) > start + most}

    def _do_records(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        tenant, = self._need(f, "tenant_id")
        found = self._chosen(f, tenant)
        start, most = _whole(f.get("offset", 0), "offset", 0), self._most(f)
        return {"count": len(found), "totals_of_all": totals(found), "records": found[start:start + most], "offset": start, "more": len(found) > start + most}

    def _do_trace(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        """From a figure back to its row, as the row came."""
        tenant, ref = self._need(f, "tenant_id", "ref")
        batch_id, _, number = ref.rpartition(":row:")
        batch = self._batch(tenant, batch_id or ref)
        row = next((r for r in json.loads(batch["rows"]) if str(r["row"]) == number), None)
        if row is None:
            raise ValueError(f"{batch['batch_id']} has no row {number[:20]!r}")
        kept = json.loads(self._records.get(tenant, {}).get(batch["batch_id"], "{}")).get(ref)
        return {"ref": ref, "record": kept["record"] if kept else None, "row": {k: v for k, v in row.items() if k != "faults"},
                "batch": self._summary(batch, tenant), "read_as": batch["how"]}

    def _do_check(self, f: Dict[str, Any], beside: Mapping[str, Any]) -> Dict[str, Any]:
        """What does not hold, with the rows: of the rows given with the call, or of the records that are kept."""
        most = self._most(f)
        asked = [name for name in CHECKS if f.get(name)]
        if not asked:
            raise ValueError(f"say what is to be checked: {', '.join(CHECKS)}")
        left: Dict[str, Any] = {}
        if f.get("rows") is not None or f.get("file_path"):
            read = self._do_read({**{k: v for k, v in f.items() if k != "required"}, "limit": int(self.config.get("max_rows"))}, beside)
            records = [{**r, "ref": f"row:{r['row']}"} for r in read["records"]["shown"]]
            unread = [{**{k: r[k] for k in ("row", "reasons", "of") if k in r}} for state in ("refused", "known_already", "left_out") for r in read[state]["shown"]]
            left = {"rows_not_checked": _some(sorted(unread, key=lambda r: r["row"]), most)}
        else:
            records = self._chosen(f, self._need(f, "tenant_id")[0])
        found: Dict[str, List[Any]] = {}
        said: Dict[str, Any] = {}
        if "required" in asked:
            names = _names(f["required"], "required")
            found["missing"] = [{"ref": r["ref"], "fields": lacks} for r in records if (lacks := [n for n in names if n not in r])]
        if "unique" in asked:
            names = _names(f["unique"], "unique")
            groups: Dict[Tuple[str, ...], List[str]] = {}
            for r in records:
                if all(n in r for n in names):
                    groups.setdefault(tuple(str(r[n]) for n in names), []).append(r["ref"])
            found["repeated"] = [{**dict(zip(names, key)), "refs": refs} for key, refs in groups.items() if len(refs) > 1]
            found["cannot_say_if_repeated"] = [r["ref"] for r in records if any(n not in r for n in names)]
        if "lists" in asked:
            found["not_in_the_list"], found["not_said"] = [], []
            for name, values in _object(f, "lists").items():
                if not isinstance(values, (list, tuple)) or not values:
                    raise ValueError(f"lists must give for {name[:60]} the values there are")
                field, there = _key(name), {text_of(v, name) for v in values}
                found["not_in_the_list"] += [{"ref": r["ref"], "field": field, "value": r[field]} for r in records if field in r and str(r[field]) not in there]
                found["not_said"] += [{"ref": r["ref"], "field": field} for r in records if field not in r]
        if "journals" in asked:
            within = number_of(f.get("tolerance", 0), "tolerance")
            if f["journals"] is not True or within < 0:
                raise ValueError("journals must be true, and tolerance zero or more")
            books: Dict[Tuple[str, ...], List[Dict[str, Any]]] = {}
            for r in records:
                if "journal" in r:
                    books.setdefault((r["source"], r["kind"], r.get("entity_id", ""), r.get("period", ""), r["journal"], r["currency"]), []).append(r)
            if not books:
                raise ValueError("no record has a journal: say in field_map which column it is")
            said = {"journals": len(books), "journal_tolerance": written(within)}
            found["does_not_balance"] = []
            for (source, kind, company, period, journal, code), lines in books.items():
                total = sum((Decimal(r["amount"]) for r in lines), Decimal(0))
                if abs(total) > within:
                    found["does_not_balance"].append({"journal": journal, **({"entity_id": company} if company else {}), **({"period": period} if period else {}), "source": source, "kind": kind,
                                                      "currency": code, "adds_to": written(total), "refs": [r["ref"] for r in lines]})
            found["without_a_journal"] = [r["ref"] for r in records if "journal" not in r]
        return {"records": len(records), "checked": asked, "not_checked": [name for name in CHECKS if name not in asked], **said,
                "findings": {name: _some(entries, most) for name, entries in found.items()}, **left}
