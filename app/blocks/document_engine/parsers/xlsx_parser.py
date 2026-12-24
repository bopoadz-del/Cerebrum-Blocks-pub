"""XLSX Parser — Layer 1 syntactic extraction for document engine."""
import re
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional
from pathlib import Path

_LITERAL = re.compile(r'\[\$([^\]-]*)[^\]]*\]|"([^"]*)"|\\(.)|([$€£¥₹])')


def shown(cell: Any) -> str:
    """The cell's value with what its format writes beside it: a currency, a unit, a percent sign."""
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    first = str(cell.number_format or "").split(";")[0]
    bare = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", first)
    if "%" in bare:
        return f"{round(value * 100, 10):g}%"
    digits = re.search(r"[0#?]", re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', lambda m: " " * len(m.group(0)), first))
    if not digits:
        return str(value)
    before = after = ""
    for m in _LITERAL.finditer(first):
        word = next(g for g in m.groups() if g is not None).strip()
        if m.start() < digits.start():
            before += word
        else:
            after += word
    if not re.search(r"[^\W\d_]|[^\w\s().,-]", before + after):
        return str(value)
    return " ".join(part for part in (before.strip("() "), str(value), after.strip("() ")) if part)


@dataclass
class XLSXDocument:
    source: str
    sheets: Dict[str, List[List[Any]]] = field(default_factory=dict)
    headers: Dict[str, List[str]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


class XLSXParser:
    """Extract sheets, headers, and schedule-template fields from Excel."""

    def __init__(self, config: Optional[Dict] = None):
        self.config = config or {}

    def parse(self, file_path: str) -> XLSXDocument:
        path = Path(file_path)
        doc = XLSXDocument(source=str(path))

        try:
            import openpyxl
            wb = openpyxl.load_workbook(file_path, data_only=True)
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                rows = []
                if not hasattr(ws, "iter_rows"):
                    doc.warnings.append(f"{path.name}: {sheet_name} is a chart, not read")
                    continue
                for row in ws.iter_rows():
                    rows.append([shown(cell) for cell in row])
                doc.sheets[sheet_name] = rows
                if rows:
                    doc.headers[sheet_name] = [str(c).strip() for c in rows[0]]
            # A formula nobody has calculated has no value in the file: said, not left empty.
            for ws in openpyxl.load_workbook(file_path).worksheets:
                bare = [c.coordinate for row in ws.iter_rows() for c in row if c.data_type == "f" and wb[ws.title][c.coordinate].value is None]
                if bare:
                    more = f" and {len(bare) - 20} more" if len(bare) > 20 else ""
                    doc.warnings.append(f"{path.name}: {ws.title}: no saved result for the formula in {', '.join(bare[:20])}{more}; open and save the file in a spreadsheet program")
        except ImportError as e:
            raise ImportError("openpyxl not installed. Run: pip install openpyxl") from e

        return doc
