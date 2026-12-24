"""DOCX Parser — Layer 1 syntactic extraction for document engine."""
import re
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional
from pathlib import Path


@dataclass
class DOCXDocument:
    source: str
    text: str = ""
    paragraphs: List[str] = field(default_factory=list)
    headings: List[Dict[str, Any]] = field(default_factory=list)
    tables: List[List[List[str]]] = field(default_factory=list)
    lists: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


class DOCXParser:
    """Extract sections, headings, bullets, requirement tables from Word."""

    def __init__(self, config: Optional[Dict] = None):
        self.config = config or {}

    def parse(self, file_path: str) -> DOCXDocument:
        path = Path(file_path)
        doc = DOCXDocument(source=str(path))

        try:
            from docx import Document
            document = Document(file_path)

            for part in document.iter_inner_content():
                if hasattr(part, "rows"):  # a table, where it stands in the text
                    rows = [[cell.text.strip() for cell in row.cells] for row in part.rows]
                    doc.tables.append(rows)
                    doc.text += "".join("\t".join(row) + "\n" for row in rows)
                    continue
                para = part
                text = para.text.strip()
                if not text:
                    doc.text += "\n"  # an empty line parts what stands above it from what stands below
                    continue

                style = para.style.name if para.style else ""
                if style.startswith("Heading"):
                    level = 0
                    try:
                        level = int(style.replace("Heading ", ""))
                    except ValueError:
                        pass
                    doc.headings.append({"level": level, "text": text})
                elif para.style and "List" in style:
                    doc.lists.append(text)
                else:
                    doc.paragraphs.append(text)

                doc.text += text + "\n"

            # Headers and footers hold for the whole paper ("all prices are in SAR"); each once.
            seen = set()
            for section in document.sections:
                for name in ("header", "first_page_header", "even_page_header", "footer", "first_page_footer", "even_page_footer"):
                    part = getattr(section, name)
                    if part.is_linked_to_previous:
                        continue
                    lines = [p.text.strip() for p in part.paragraphs]
                    lines += ["\t".join(cell.text.strip() for cell in row.cells) for table in part.tables for row in table.rows]
                    words = "\n".join(line for line in lines if line.strip())
                    if words and words not in seen:
                        seen.add(words)
                        doc.text += f"[{'header' if 'header' in name else 'footer'}] {words}\n"

            # What this parser does not read is named.
            left_out = [what for what, part in (("footnotes", "/footnotes.xml"), ("endnotes", "/endnotes.xml"), ("comments", "/comments.xml"))
                        if any(str(p.partname).endswith(part) and re.search(rb"<w:t[ >]", p.blob) for p in document.part.package.iter_parts())]
            if document.element.body.xpath(".//w:txbxContent//w:t"):
                left_out.append("text boxes")
            if left_out:
                doc.warnings.append(f"{path.name}: its {', '.join(left_out)} are not in the text")

        except ImportError as e:
            raise ImportError("python-docx not installed. Run: pip install python-docx") from e

        return doc
