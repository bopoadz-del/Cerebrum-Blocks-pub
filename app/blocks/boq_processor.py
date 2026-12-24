"""BOQ Processor Block - Parse Excel/CSV/PDF Bills of Quantities into structured line items

What the bill says governs: the currency and the multiplier of a figure are read from its cell, its column's header, the
cell's own format or the lines above the table. Where the bill states no currency none is made up. Amounts of two currencies
are never added. What could not be read, or was not read, is named, and the answer is then "partial".
"""

import csv
import io
import logging
import math
import os
import re
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
from app.core.one_source import one_source
from app.core.product_says import NotOpened, in_folder
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

logger = logging.getLogger(__name__)


class BOQProcessorBlock(UniversalBlock):
    name = "boq_processor"
    version = "1.0.0"
    description = "Parse Excel/CSV Bills of Quantities into structured quantities and cost breakdown"
    layer = 3
    tags = ["domain", "construction", "boq", "quantities", "excel"]
    requires = []

    default_config = {
        # The currency of figures that state none. The product's to say; without it such a figure has no currency.
        "currency": None,
        "include_zero_qty": False,
    }

    ui_schema = {
        "input": {
            "type": "file",
            "accept": [".xlsx", ".xls", ".csv", ".pdf"],
            "placeholder": "Upload BOQ spreadsheet (.xlsx, .csv) or BOQ PDF...",
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "item_count", "type": "number", "label": "Line Items"},
                {"name": "total_cost", "type": "number", "label": "Total Cost"},
                {"name": "currency", "type": "text", "label": "Currency"},
                {"name": "totals_by_currency", "type": "json", "label": "Totals by currency"},
                {"name": "line_items", "type": "list", "label": "Line Items"},
                {"name": "cost_breakdown", "type": "json", "label": "Cost Breakdown"},
            ],
        },
        "quick_actions": [
            {"icon": "📊", "label": "Parse BOQ", "prompt": "Parse and summarize this Bill of Quantities"},
            {"icon": "💰", "label": "Cost Summary", "prompt": "Give me a cost breakdown by trade/division"},
        ],
    }

    # Common BOQ column name aliases
    _COL_MAP = {
        "description": ["description", "item_description", "work_item", "item", "activity", "desc", "name"],
        "quantity": ["quantity", "qty", "count", "no", "number"],
        "unit": ["unit", "uom", "u/m", "unit_of_measure", "measure"],
        "rate": ["rate", "unit_cost", "unit_price", "price", "unit_rate", "cost_per_unit", "cost/unit"],
        "total": ["total", "total_cost", "amount", "line_total", "extended_price", "cost", "value"],
        "section": ["section", "division", "trade", "category", "csi_div", "package", "work_package"],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if params.get("action") in ("status", "health"):
            return {"status": "success", "ready": True}
        inside = input_data if isinstance(input_data, dict) else {}
        # Said inside the input it counts too; where the two differ the base has refused the call.
        settings = {k: inside[k] for k in ("sheet_name", "currency", "include_zero_qty") if inside.get(k) is not None}
        # in_folder holds a file that only the request names to the folder; its name alone is enough there.
        input_data = one_source(input_data, params if params.get("file_path") else None, ("file_path",))
        params = {**settings, **params}
        data = input_data if isinstance(input_data, dict) else {}

        file_path = data.get("file_path") or data.get("text") or data.get("input") or (input_data if isinstance(input_data, str) else "")
        if file_path and not params.get("file_path"):
            try:
                file_path = in_folder(file_path, params, self.config)
            except NotOpened as why:
                return {"status": "error", "error": str(why)}
        if not file_path or not os.path.exists(str(file_path)):
            return {
                "status": "error",
                "error": "No valid BOQ file provided. Upload .xlsx, .xls, or .csv",
            }

        ext = os.path.splitext(file_path)[1].lower()
        try:
            # Decrypt-to-temp when the stored file is encrypted at rest;
            # open_plaintext is a no-op for plaintext / legacy files.
            from app.core.file_crypto import open_plaintext
            source_name = os.path.basename(str(file_path))
            with open_plaintext(str(file_path)) as plain_path:
                if ext == ".csv":
                    return await self._parse_csv(plain_path, params)
                elif ext in (".xlsx", ".xls"):
                    return await self._parse_excel(plain_path, params)
                elif ext == ".pdf":
                    return await self._parse_pdf(plain_path, params, source_name=source_name)
                else:
                    return {
                        "status": "error",
                        "error": f"Unsupported format: {ext}. Use .xlsx, .csv, or .pdf",
                    }
        except ImportError as e:
            return {
                "status": "error",
                "error": f"Missing dependency: {e}. Run: pip install pandas openpyxl pdfplumber",
            }
        except Exception as e:
            return {"status": "error", "error": f"Parse error: {e}"}

    async def _parse_csv(self, file_path: str, params: Dict) -> Dict:
        with open(file_path, "r", encoding="utf-8-sig", newline="") as fh:
            text = fh.read()
        first = text.split("\n", 1)[0]
        delimiter = max(",;\t", key=first.count) if any(d in first for d in ",;\t") else ","
        problems: List[str] = []
        rows: List[List[Any]] = []
        try:
            for row in csv.reader(io.StringIO(text), delimiter=delimiter, strict=True):
                rows.append(row)
        except csv.Error as exc:
            problems.append(f"the file breaks off or is damaged after row {len(rows)}: {exc}")
        while rows and not any(c.strip() for c in rows[-1]):
            rows.pop()
        hdr = self._detect_header_row(rows)
        if len(rows) > hdr + 1 and len(rows[-1]) < len(rows[hdr]):
            problems.append(f"the last row has {len(rows[-1])} of {len(rows[hdr])} columns: the file seems to be cut there")
        return self._bill(rows, params, problems=problems)

    async def _parse_excel(self, file_path: str, params: Dict) -> Dict:
        # Engine by format: openpyxl reads only zip-based .xlsx; a legacy
        # BIFF .xls dies there with "File is not a zip file".
        sheets, problems = (self._xls_sheets if str(file_path).lower().endswith(".xls") else self._xlsx_sheets)(file_path)
        wanted = params.get("sheet_name")
        if isinstance(wanted, int) and not isinstance(wanted, bool) and 0 <= wanted < len(sheets):
            wanted = list(sheets)[wanted]
        if wanted is not None and wanted not in sheets:
            return {"status": "error", "error": f"there is no sheet {str(wanted)[:60]!r} in this file", "sheets": list(sheets)}
        # A bill opens with cover sheets and banner rows: the first sheet that has a table of items is read, and one with
        # quantities before one of amounts alone, which is a summary of the others.
        bills = [name for name, rows in sheets.items() if self._has_items(rows)]
        measured = [name for name in bills if "quantity" in self._columns_of(sheets[name])]
        name = wanted if wanted is not None else (measured or bills or list(sheets))[0]
        others = [n for n in bills if n != name]
        told = self._bill(sheets[name], params, problems=[p for n, p in problems if n == name],
                          left=[f"sheet {n!r} also has items and was not read: name it with sheet_name" for n in others])
        no_table = [n for n, rows in sheets.items() if n != name and n not in bills and any(_text(c) for row in rows for c in row)]
        if told.get("status") == "error" and no_table:
            told["error"] += f"; no table of items was found in the sheets {', '.join(map(repr, no_table))} either"
        return {**told, "sheet": name, "sheets": list(sheets), "sheets_not_read": others, "sheets_without_a_table": no_table}

    @staticmethod
    def _xlsx_sheets(file_path: str) -> Tuple[Dict[str, List[List[Any]]], List[Tuple[str, str]]]:
        """Every sheet's rows. A currency that stands only in a cell's format is put with its figure."""
        from openpyxl import load_workbook

        book = load_workbook(file_path, data_only=True)
        formulas = load_workbook(file_path, read_only=True)
        sheets: Dict[str, List[List[Any]]] = {}
        problems: List[Tuple[str, str]] = []
        for ws in book.worksheets:
            rows = []
            for row in ws.iter_rows():
                cells = []
                for cell in row:
                    value = cell.value
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        currency = _currency_in(cell.number_format or "")
                        if currency:
                            value = f"{currency} {Decimal(repr(value)):f}"
                    cells.append(value)
                rows.append(cells)
            sheets[ws.title] = rows
            empty = 0
            for r, row in enumerate(formulas[ws.title].iter_rows(values_only=True)):
                for c, value in enumerate(row):
                    if isinstance(value, str) and value.startswith("=") and r < len(rows) and c < len(rows[r]) and rows[r][c] is None:
                        empty += 1
            if empty:
                problems.append((ws.title, f"{empty} formula cells hold no stored result: open the file in a spreadsheet program and save it"))
        formulas.close()
        return sheets, problems

    @staticmethod
    def _xls_sheets(file_path: str) -> Tuple[Dict[str, List[List[Any]]], List[Tuple[str, str]]]:
        import pandas as pd

        books = pd.read_excel(file_path, sheet_name=None, engine="xlrd", header=None)
        return {str(name): df.values.tolist() for name, df in books.items()}, []

    def _columns_of(self, rows: List[List[Any]]) -> Dict[str, str]:
        return self._resolve_columns([_text(c) for c in rows[self._detect_header_row(rows)]]) if rows else {}

    def _has_items(self, rows: List[List[Any]]) -> bool:
        resolved = self._columns_of(rows)
        return "description" in resolved and len(resolved) >= 2 and len(rows) > self._detect_header_row(rows) + 1

    # How many leading rows to scan for the real column header. Contract
    # volumes open with project/employer/bill-number banner rows; 60 covers
    # every real bill seen while keeping the scan trivial.
    _HEADER_SCAN_ROWS = 60

    def _detect_header_row(self, df_raw) -> int:
        """Row index of the actual column header, or 0.

        A header row is the first row whose cells resolve to at least two
        DISTINCT canonical columns, one of which is `description`. Matching
        through _resolve_columns keeps this in lockstep with the alias map.
        """
        rows = df_raw.values.tolist() if hasattr(df_raw, "values") else df_raw
        for i in range(min(self._HEADER_SCAN_ROWS, len(rows))):
            cells = [str(c).strip() for c in rows[i]]
            resolved = self._resolve_columns(cells)
            if "description" in resolved and len(resolved) >= 2:
                return i
        return 0

    async def _parse_pdf(
        self, file_path: str, params: Dict, source_name: str = ""
    ) -> Dict:
        """Extract tabular BOQ data from a PDF via pdfplumber.

        Walks every page, calls ``page.extract_tables()``, treats row 0 of
        each table as a header, then groups tables by header signature so
        continuation pages with identical headers concatenate into a single
        DataFrame. The largest group is the BOQ and dispatches through
        ``_process_dataframe`` (same path Excel/CSV use).

        If no extractable tables exist (pure-image scan that wasn't OCR'd),
        returns raw page text with status "partial" so an LLM caller can
        extract line items, or an honest error when there is no text either.
        """
        # Memory guard: pdfplumber builds every page's table grid in memory;
        # on a large priced BOQ this can OOM the worker. Refuse cleanly.
        _PDF_MAX_MB = 32.0
        size_mb = os.path.getsize(file_path) / (1024 * 1024)
        if size_mb > _PDF_MAX_MB:
            return {
                "status": "error",
                "error": (
                    f"This BOQ PDF is too large to parse on the server "
                    f"({size_mb:.1f} MB, limit {_PDF_MAX_MB:.0f} MB). PDF table "
                    f"extraction loads the whole file into memory and can crash "
                    f"the server. Please upload the .xlsx or .csv version of "
                    f"this BOQ instead."
                ),
                "boq_pdf_too_large": True,
                "size_mb": round(size_mb, 1),
                "max_mb": _PDF_MAX_MB,
            }

        import pdfplumber

        groups: Dict[Tuple[str, ...], List[List[str]]] = {}
        primary_headers_for: Dict[Tuple[str, ...], List[str]] = {}
        page_table_count = 0
        pages_skipped = 0
        pages_skipped_reasons: List[Dict[str, Any]] = []

        with pdfplumber.open(file_path) as pdf:
            for page_index, page in enumerate(pdf.pages, 1):
                try:
                    tables = page.extract_tables() or []
                except Exception as exc:
                    logger.warning(
                        "boq_processor: page %s extract_tables failed: %s",
                        page_index,
                        exc,
                    )
                    pages_skipped += 1
                    pages_skipped_reasons.append({
                        "page": page_index,
                        "stage": "extract_tables",
                        "error": str(exc), "error_kind": error_kind(exc),
                    })
                    continue
                for tbl in tables:
                    if not tbl or len(tbl) < 2:
                        continue
                    headers_raw = [(str(c or "").strip()) for c in tbl[0]]
                    if not any(headers_raw):
                        continue
                    n_cols = len(headers_raw)
                    if n_cols < 2:
                        continue
                    key = tuple(self._normalize_col(h) for h in headers_raw)
                    norm_rows: List[List[str]] = []
                    for row in tbl[1:]:
                        if row is None:
                            continue
                        cells = [(str(c) if c is not None else "") for c in row]
                        if len(cells) < n_cols:
                            cells = cells + [""] * (n_cols - len(cells))
                        elif len(cells) > n_cols:
                            cells = cells[:n_cols]
                        if not any(s.strip() for s in cells):
                            continue
                        norm_rows.append(cells)
                    if not norm_rows:
                        continue
                    groups.setdefault(key, []).extend(norm_rows)
                    primary_headers_for.setdefault(key, headers_raw)
                    page_table_count += 1

        if not groups:
            # No clean table grid — normal for scanned BOQ PDFs. Return
            # per-page text so an LLM caller can extract line items.
            page_texts: List[Dict[str, Any]] = []
            with pdfplumber.open(file_path) as pdf:
                for i, page in enumerate(pdf.pages, 1):
                    try:
                        t = (page.extract_text() or "").strip()
                    except Exception as exc:
                        logger.warning(
                            "boq_processor: page %s extract_text failed: %s",
                            i,
                            exc,
                        )
                        pages_skipped += 1
                        pages_skipped_reasons.append({
                            "page": i,
                            "stage": "extract_text",
                            "error": str(exc), "error_kind": error_kind(exc),
                        })
                        t = ""
                    if t:
                        page_texts.append({"page": i, "text": t})
            if page_texts:
                return {
                    "status": "partial",
                    "source_format": "pdf",
                    "note": (
                        "PDF has no clean tabular structure (likely scanned). "
                        "Returning raw page text — pass to an LLM for BOQ "
                        "line-item extraction."
                    ),
                    "page_count": len(page_texts),
                    "page_texts": page_texts,
                    "pages_skipped": pages_skipped,
                    "pages_skipped_reasons": pages_skipped_reasons,
                }
            return {
                "status": "error",
                "error": (
                    "No extractable tables or text found in this PDF. The file "
                    "may be a pure-image scan that hasn't been OCR'd. Run OCR "
                    "first or re-upload as .xlsx/.csv."
                ),
                "pages_skipped": pages_skipped,
                "pages_skipped_reasons": pages_skipped_reasons,
            }

        best_key = max(groups.keys(), key=lambda k: len(groups[k]))
        others = [k for k in groups if k != best_key]
        left = [f"a table with the columns {primary_headers_for[k]} and {len(groups[k])} rows was not read" for k in others
                if "description" in (r := self._resolve_columns(primary_headers_for[k])) and len(r) >= 2]
        if pages_skipped:
            left.append(f"{pages_skipped} pages could not be read")
        result = self._bill([primary_headers_for[best_key], *groups[best_key]], params, problems=left)
        if isinstance(result, dict):
            result.setdefault("source_format", "pdf")
            result["pdf_tables_total"] = page_table_count
            result["pdf_rows_used"] = len(groups[best_key])
            result["pdf_tables_not_read"] = [{"columns": primary_headers_for[k], "rows": len(groups[k])} for k in others]
            result["pages_skipped"] = pages_skipped
            result["pages_skipped_reasons"] = pages_skipped_reasons
        return result

    #: The order the fields choose their column in: a column is one thing, and what its words say for certain goes first.
    _CHOOSE = ("quantity", "rate", "total", "unit", "description", "section")

    @staticmethod
    def _says(column: str) -> str:
        """What the words of a header say for certain: a "Total quantity" counts, a "Total price" is a sum, a "Unit price" a rate."""
        words = set(column.split("_"))
        if words & {"rate", "rates"} or (words & {"unit", "per"} and words & {"price", "cost"}):
            return "rate"
        if words & {"quantity", "quantities", "qty"}:
            return "quantity"
        return "total" if words & {"total", "amount"} else ""

    def _resolve_columns(self, columns: List[str]) -> Dict[str, str]:
        """Map alias-set field names to actual DataFrame column names.

        Each field takes a column whose name is one of its aliases, else one
        that has an alias among its words, so columns like 'unit_rate_in_sar'
        still resolve. No column is taken for two fields, nor for another
        field than the one its words name.
        """
        normalized = [self._normalize_col(c) for c in columns]
        says = [self._says(n) for n in normalized]
        named = next((i for i, n in enumerate(normalized) if n in self._COL_MAP["description"]), None)
        found: Dict[str, int] = {}
        for field in self._CHOOSE:
            aliases = self._COL_MAP[field]
            free = [i for i in range(len(columns)) if i not in found.values() and says[i] in ("", field)]
            if field == "quantity" and named is not None:  # "No." before the description numbers the lines
                free = [i for i in free if i > named or not {"no", "number"} & set(normalized[i].split("_"))]
            exact = [i for alias in aliases for i in free if normalized[i] == alias]
            within = [i for alias in sorted(aliases, key=len, reverse=True) for i in free
                      if alias in normalized[i].split("_") or normalized[i].startswith(alias + "_") or normalized[i].endswith("_" + alias)]
            # "Quantity/unit" beside "Total quantity": the whole of it is what the bill counts.
            whole = [i for i in within if "total" in normalized[i].split("_")] if field == "quantity" else []
            fits = [*whole, *exact, *within]
            if fits:
                found[field] = fits[0]
        resolved = {field: columns[found[field]] for field in self._COL_MAP if field in found}
        # "Amount" is a number of units only where no quantity, no rate, no currency and a unit say so.
        if "total" in found and normalized[found["total"]] == "amount" and "unit" in resolved and not {"quantity", "rate"} & resolved.keys() and not _currency_in(resolved["total"]):
            resolved["quantity"] = resolved.pop("total")
        # A table that counts and prices, and names what it counts only by its category, has no other column of descriptions.
        if "description" not in resolved and "section" in resolved and {"quantity", "unit"} <= resolved.keys() and resolved.keys() & {"rate", "total"}:
            resolved["description"] = resolved.pop("section")
        return resolved

    @staticmethod
    def _normalize_col(name: str) -> str:
        """Reduce a raw column header to a canonical token for alias matching.

        Strips parenthesized suffixes (currency / unit hints) and trailing
        currency tokens, then lowercases and replaces spaces/slashes with
        underscores. Matches real BOQ headers like 'Rate (SAR)',
        'Amount (USD)', 'Qty.', 'Item No.' against the short alias list.
        """
        import re
        n = name.strip()
        n = re.sub(r"\s*\([^)]*\)\s*$", "", n)
        n = re.sub(
            r"[\s,;:]+(SAR|USD|AED|EUR|GBP|JPY|CNY|AUD|CAD|KWD|QAR|BHD|OMR)\b\.?$",
            "",
            n,
            flags=re.IGNORECASE,
        )
        n = n.rstrip(" .,:;")
        n = re.sub(r"\s", "_", n.lower()).replace("/", "_").replace("-", "_")
        n = re.sub(r"_+", "_", n).strip("_")
        return n

    def _process_dataframe(self, df, params: Dict) -> Dict:
        return self._bill([[str(c) for c in df.columns], *df.values.tolist()], params, header=0)

    #: How many rows that were not read are shown; their whole number is always given.
    _SHOWN = 50

    def _bill(self, rows: List[List[Any]], params: Dict, problems: Optional[List[str]] = None,
              left: Optional[List[str]] = None, header: Optional[int] = None) -> Dict:
        """The items of one table, and everything that kept it from being the whole of it."""
        if not rows:
            return {"status": "error", "error": "the file is empty"}
        hdr = self._detect_header_row(rows) if header is None else header
        head = [_text(c) for c in rows[hdr]]
        resolved = self._resolve_columns(head)
        where = {field: head.index(column) for field, column in resolved.items()}
        include_zero = params.get("include_zero_qty", self.config.get("include_zero_qty", False))
        given = params.get("currency") or self.config.get("currency")

        # The lines above the table may say what all of it is in.
        above = {c for row in rows[:hdr] for cell in row if (c := _currency_in(_text(cell)))}
        stated = above.pop() if len(above) == 1 else None
        columns = {f: _currency_in(resolved[f]) for f in ("rate", "total") if f in resolved}
        times = {f: _multiplier_in(resolved[f]) for f in ("rate", "total") if f in resolved}

        def money(row: List[Any], field: str) -> Tuple[Optional[float], Optional[str], Optional[str]]:
            number, currency, rest, problem = _figure(row[where[field]] if field in where and where[field] < len(row) else None, money=True)
            currency = currency or columns.get(field) or stated or None
            if given and currency in (None, "$"):
                currency = given
            if number is not None:
                number *= times.get(field, 1)
            return number, currency, problem

        items: List[Dict] = []
        unread: List[Dict[str, Any]] = []
        amounts_only: List[Dict[str, Any]] = []
        no_quantity = headings = 0
        for at, row in enumerate(rows[hdr + 1:], hdr + 2):
            row = [None if isinstance(c, float) and math.isnan(c) else c for c in row]
            cells = [_text(c) for c in row]
            if not any(cells) or cells == head:
                continue
            get = lambda field: cells[where[field]] if field in where and where[field] < len(cells) else ""  # noqa: E731
            description = get("description")
            if description.lower() == "nan":
                description = ""
            qty, _, qty_unit, qty_problem = _figure(row[where["quantity"]] if "quantity" in where and where["quantity"] < len(row) else None)
            rate, rate_currency, rate_problem = money(row, "rate")
            total, total_currency, total_problem = money(row, "total")
            wrong = [f"{name} {get(name)!r}: {p}" for name, p in (("quantity", qty_problem), ("rate", rate_problem), ("total", total_problem)) if p]
            if not description:
                if wrong or qty or rate or total:
                    unread.append({"row": at, "why": "no description", "cells": cells})
                continue
            if qty is None and rate is None and total is None and not wrong:
                headings += 1
                continue
            if not wrong and not qty:
                if total and rate is None:
                    # A lump sum or a subtotal: the words tell which, and adding a subtotal counts twice. Shown, not added.
                    amounts_only.append({"row": at, "description": description, "amount": round(total, 2), "currency": total_currency})
                    continue
                if not include_zero and not total:
                    no_quantity += 1
                    continue
            source = "the bill" if total is not None else None
            currency = total_currency if total is not None else rate_currency
            if not total and qty and rate and not total_problem:
                total, source, currency = qty * rate, "quantity x rate", rate_currency
            if wrong:
                unread.append({"row": at, "why": "; ".join(wrong), "cells": cells})
            unit = get("unit")
            items.append({
                "item_key": description.lower().replace(" ", "_")[:50],
                "description": description,
                "quantity": qty if qty is not None or qty_problem or "quantity" not in where else 0.0,
                "unit": (unit if unit.lower() != "nan" else "") or qty_unit or "",
                "unit_cost": rate if rate is not None or rate_problem else 0.0,
                "total_cost": round(total, 2) if total is not None else None if wrong else 0.0,
                "total_from": source,
                "section": (s if (s := get("section")) and s.lower() != "nan" else "General"),
                "currency": currency,
                **({"unit_cost_currency": rate_currency} if rate is not None and rate_currency != currency else {}),
                "row": at,
            })

        totals: Dict[Optional[str], float] = {}
        sections: Dict[str, Dict[Optional[str], float]] = {}
        for item in items:
            if item["total_cost"]:
                totals[item["currency"]] = totals.get(item["currency"], 0.0) + item["total_cost"]
            of = sections.setdefault(item["section"], {})
            of[item["currency"]] = of.get(item["currency"], 0.0) + (item["total_cost"] or 0.0)
        one = len(totals) <= 1
        currency = next(iter(totals)) if len(totals) == 1 else given if not totals else None
        total_cost = round(sum(totals.values()), 2) if one else None
        name = lambda c: c or "not stated"  # noqa: E731
        breakdown = {
            section: {"total": round(sum(of.values()), 2), "percentage": round(sum(of.values()) / total_cost * 100, 1) if total_cost else 0} if one
            else {"total": None, "by_currency": {name(c): round(v, 2) for c, v in of.items() if v}, "percentage": None}
            for section, of in sorted(sections.items(), key=lambda x: sum(x[1].values()), reverse=True)
        }

        warnings = [*(problems or []), *(left or [])]
        if unread:
            warnings.append(f"{len(unread)} rows have a figure that could not be read or no description; their amounts are not in the total")
        if items and "quantity" not in where:
            warnings.append("no column of quantities was found: the quantities are not given")
        partial = bool(warnings)
        if not one:
            warnings.append("the bill is in more than one currency: the amounts are not added")
        if None in totals:
            warnings.append("the bill states no currency for these amounts: name it with currency")
        if given and any(c not in (None, given) for c in totals):
            warnings.append(f"the bill states its own currency; {given}, said as the currency of figures without one, is not used for those")
        if amounts_only:
            warnings.append(f"{len(amounts_only)} rows have an amount without quantity and rate, lump sums or subtotals: listed in amounts_only, not in the total")
        told = {
            "status": "partial" if partial else "success",
            "complete": not partial,
            "item_count": len(items),
            "total_cost": total_cost,
            "currency": currency,
            "totals_by_currency": {name(c): round(v, 2) for c, v in totals.items()},
            "line_items": items,
            "cost_breakdown": breakdown,
            "sections": list(sections),
            "columns_detected": resolved,
            "multipliers": {resolved[f]: t for f, t in times.items() if t != 1},
            "amounts_only": amounts_only,
            "rows_not_read": unread[:self._SHOWN],
            "rows_not_read_count": len(unread),
            "rows_without_quantity": no_quantity,
            "heading_rows": headings,
            "warnings": warnings,
        }
        if not items:
            told.update(status="error", complete=False, error="no line items were found" + ("" if "description" in resolved else ": no header row with a description column"))
        return told


#: Active ISO 4217 codes, less ALL and TOP, which are words in a heading.
_CODES = frozenset((
    "AED AFN AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK "
    "DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR "
    "KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB "
    "PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TRY TTD TWD TZS "
    "UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWG").split())
#: Other ways these are written. A bare dollar or yen sign is several countries' and stays the sign.
_SIGNS = (("US$", "USD"), ("A$", "AUD"), ("C$", "CAD"), ("HK$", "HKD"), ("S$", "SGD"), ("R$", "BRL"), ("€", "EUR"), ("£", "GBP"), ("₹", "INR"),
          ("₺", "TRY"), ("₩", "KRW"), ("₽", "RUB"), ("¥", "¥"), ("$", "$"))
_LOCAL = {"SR": "SAR", "S.R.": "SAR", "SRS": "SAR", "DHS": "AED", "DH": "AED", "RS": "Rs", "RS.": "Rs"}
_MANY = r"(thousands?|k|millions?|mn|mln|billions?|bn)"
_TIMES = {"t": 1e3, "k": 1e3, "m": 1e6, "b": 1e9}
_NUMBER = re.compile(r"(?<![\w.,])[-+−]?\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:[  ]\d{3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})+,\d+|\d+(?:\.\d+)?|\.\d+)(?![\d.,]*\d)")


def _text(cell: Any) -> str:
    return "" if cell is None or (isinstance(cell, float) and math.isnan(cell)) else str(cell).strip()


def _currency_in(text: str) -> Optional[str]:
    """The one currency a text names, or None; two are none."""
    found = {c for c in re.findall(r"(?<![A-Za-z])[A-Z]{3}(?![A-Za-z])", text) if c in _CODES}
    found |= {_LOCAL[w.upper()] for w in re.findall(r"(?<![A-Za-z.])(?:S\.R\.|[A-Za-z]{2,3}\.?)(?![A-Za-z])", text) if w.upper() in _LOCAL}
    rest = text
    for sign, code in _SIGNS:
        if sign in rest:
            found.add(code)
            rest = rest.replace(sign, " ")
    if len(found) == 2 and "$" in found:  # "USD ($)": the sign adds nothing to a code
        found.discard("$")
    return found.pop() if len(found) == 1 else None


def _multiplier_in(header: str) -> float:
    if re.search(r"(?:['’`‘]|\(|\b[x×]\s*1[, ]?)000s?\b", header):
        return 1e3
    word = re.search(r"\b" + _MANY + r"\b", header, re.IGNORECASE)
    return _TIMES[word.group(1)[0].lower()] if word else 1


def _figure(cell: Any, money: bool = False) -> Tuple[Optional[float], Optional[str], Optional[str], Optional[str]]:
    """(number, currency, what else stands there, why it could not be read). An empty cell is no number and no problem."""
    if isinstance(cell, (int, float, Decimal)) and not isinstance(cell, bool):
        return (float(cell), None, None, None) if math.isfinite(cell) else (None, None, None, None)
    text = _text(cell)
    if not text or text.lower() == "nan" or not text.strip("-–— ."):
        return None, None, None, None
    found = list(_NUMBER.finditer(text))
    if not found:
        return None, None, None, "it holds no number that can be read for certain"
    first = found[0]
    digits = first.group(1)
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d+", digits):
        digits = digits.replace(".", "").replace(",", ".")
    number = float(re.sub(r"[,  ]", "", digits))
    before, after = text[:first.start()], text[first.end():]
    if first.group(0)[0] in "-−" or (before.strip().endswith("(") and after.strip().startswith(")")):
        number = -number
    currency = _currency_in(before + " " + after)
    if not money:
        # "100 m3": the rest is the unit. A second number that is no part of a unit is another figure.
        if len(found) > 1 or before.strip(" (~+-−"):
            return None, None, None, "it holds more than one number and a unit"
        return number, currency, after.strip(" )") or None, None
    many = re.match(r"\s*" + _MANY + r"\b", after, re.IGNORECASE)
    if many:
        number, after = number * _TIMES[many.group(1)[0].lower()], after[many.end():]
    rest = (before + " " + after)
    for word in [*_CODES, *(s for s, _ in _SIGNS)]:
        if word in rest:
            rest = rest.replace(word, " ")
    rest = re.sub(r"(?<![A-Za-z.])(?:S\.R\.|SRS?|Dhs?|Rs)\.?(?![A-Za-z])", " ", rest, flags=re.IGNORECASE).strip(" ()-−+.")
    if rest.startswith("/") or re.match(r"per\b", rest, re.IGNORECASE):  # "30 / m3": what it is the price of
        rest = ""
    if rest or len(found) > 1:  # "25 per 100 m2" is no price of one
        return None, currency, None, "it holds more than a sum of money"
    return number, currency, None, None
