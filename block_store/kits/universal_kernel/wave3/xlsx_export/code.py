"""Neutral XLSX workbook builder.

Text is written as text: what stands in a cell came from somebody, and a "=..." of theirs would run in the reader's
spreadsheet program. This kernel writes no formulas.
"""

from __future__ import annotations

import io
import json
import warnings
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

#: The most characters a cell can hold. openpyxl cuts what is beyond, without a word.
CELL_LIMIT = 32767


class XLSXExportError(ValueError):
    """Raised when an XLSX export cannot be completed."""


@dataclass
class WorkbookBuilder:
    """Builder for neutral XLSX workbooks."""

    _workbook: Workbook = field(default_factory=Workbook, init=False)
    _sheets: Dict[str, Any] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        # Remove the default sheet so callers control sheet names.
        self._workbook.remove(self._workbook.active)

    def add_sheet(self, name: str) -> Any:
        """Create a new worksheet and return it."""
        if name in self._sheets:
            raise XLSXExportError(f"sheet '{name}' already exists")
        worksheet = self._workbook.create_sheet(title=name)
        self._sheets[name] = worksheet
        return worksheet

    def _require_sheet(self, name: str) -> Any:
        worksheet = self._sheets.get(name)
        if worksheet is None:
            raise XLSXExportError(f"sheet '{name}' does not exist")
        return worksheet

    def add_header(self, sheet: str, headers: List[Any]) -> None:
        """Write a header row to the sheet."""
        worksheet = self._require_sheet(sheet)
        for column, value in enumerate(headers, start=1):
            self._fill(worksheet.cell(row=1, column=column), value)

    def add_row(self, sheet: str, row: List[Any]) -> None:
        """Append a data row to the sheet."""
        worksheet = self._require_sheet(sheet)
        worksheet.append([self._fill(WriteOnlyCell(worksheet), value) for value in row])

    def _fill(self, cell: Any, value: Any) -> Any:
        """Put a value in a cell: text stays text, whatever it begins with."""
        value = self._coerce(value)
        if isinstance(value, str) and len(value) > CELL_LIMIT:
            raise XLSXExportError(f"a text of {len(value)} characters does not fit in a cell, which holds {CELL_LIMIT}")
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"
            # so that a program that opens and edits the cell keeps it text too
            cell.quotePrefix = value.startswith(("=", "+", "-", "@"))
        return cell

    def _coerce(self, value: Any) -> Any:
        """Convert invalid cell types to strings; fail-closed but explicit."""
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, (list, dict)):
            warnings.warn("complex cell value converted to JSON string", stacklevel=4)
            return json.dumps(value, sort_keys=True)
        warnings.warn("non-primitive cell value converted to string", stacklevel=4)
        return str(value)

    def to_bytes(self) -> bytes:
        """Serialize the workbook to bytes."""
        buf = io.BytesIO()
        self._workbook.save(buf)
        return buf.getvalue()


def export_table(
    headers: Optional[List[Any]] = None,
    rows: Optional[List[List[Any]]] = None,
    title: str = "export",
) -> bytes:
    """Convenience export of headers and rows to a single-sheet workbook."""
    headers = headers or []
    rows = rows or []
    builder = WorkbookBuilder()
    builder.add_sheet(title)
    if headers:
        builder.add_header(title, headers)
    for row in rows:
        builder.add_row(title, row)
    return builder.to_bytes()
