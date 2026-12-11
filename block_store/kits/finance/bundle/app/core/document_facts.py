"""Structural fact extraction from document text.

The v2 domain blocks read real documents: statements, reports, records,
certificates, contracts. Those documents state their facts in a handful of
structural shapes, whatever the domain:

* label/value lines -- ``Revenue: $4.2 million``, ``- Occupancy ..... 87.4%``,
  ``Batch No. = AB-2291``;
* tables -- pipe tables, tab- or space-aligned columns with a header row
  (``Metric | FY2025 | FY2024``), test/specification/result tables;
* prose -- ``revenue rose 12% to $4.2 million``, ``on-time performance was
  91.3%``, ``the hotel sold 1,245 room nights``;
* identifiers -- ``Invoice No. INV-2291``, ``Case No. 2:24-cv-01234`` and the
  domain's own code formats (ISIN, NDC, aircraft registration, ...);
* named parties -- ``between Acme Ltd ("Seller") and ...``, ``Auditor: ...``;
* conclusions -- an audit opinion, an inspection outcome, a decision.

This module reads those shapes. It knows no document, no entity and no
figure: every value it returns is read from the text it is given, and the
domain blocks supply only their vocabulary (the labels of their standard
metrics, their identifier formats, their party roles and their conclusion
wording).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# numbers
# ---------------------------------------------------------------------------

CURRENCY_SYMBOLS = {
    "US$": "USD", "A$": "AUD", "AU$": "AUD", "C$": "CAD", "CA$": "CAD", "S$": "SGD",
    "HK$": "HKD", "NZ$": "NZD", "R$": "BRL", "$": "USD", "€": "EUR", "£": "GBP",
    "¥": "JPY", "₹": "INR", "₩": "KRW", "₺": "TRY", "₦": "NGN", "₪": "ILS",
}
CURRENCY_CODES = frozenset({
    "USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "SGD", "HKD", "CNY",
    "RMB", "INR", "AED", "SAR", "QAR", "KWD", "BHD", "OMR", "EGP", "ZAR", "SEK",
    "NOK", "DKK", "PLN", "BRL", "MXN", "TRY", "KRW", "MYR", "THB", "IDR", "PHP",
    "VND", "ILS", "JOD", "MAD", "TND", "NGN", "KES", "CZK", "HUF", "RON", "CLP",
    "COP", "PEN", "ARS", "PKR", "BDT", "LKR", "TWD",
})
SCALE_WORDS = {
    "thousand": 1e3, "thousands": 1e3, "k": 1e3, "million": 1e6, "millions": 1e6,
    "mn": 1e6, "mm": 1e6, "mio": 1e6, "m": 1e6, "billion": 1e9, "billions": 1e9,
    "bn": 1e9, "b": 1e9, "trillion": 1e12, "tn": 1e12, "lakh": 1e5, "crore": 1e7,
}
#: Units a number can carry; anything else after a number is prose.
UNIT_WORDS = frozenset({
    "hours", "hour", "hrs", "hr", "h", "minutes", "minute", "mins", "min", "seconds",
    "sec", "days", "day", "nights", "night", "weeks", "week", "months", "month",
    "years", "year", "yrs", "kg", "g", "mg", "mcg", "µg", "ug", "ng", "ml", "l",
    "mmol/l", "mg/dl", "g/dl", "mmhg", "bpm", "mg/ml", "iu", "cm", "mm", "km", "nm",
    "ft", "m", "lbs", "lb", "tonnes", "tons", "t", "units", "unit", "rooms", "room",
    "guests", "students", "credits", "credit", "cycles", "flights", "passengers",
    "pax", "seats", "tablets", "capsules", "vials", "doses", "employees", "shares",
    "items", "orders", "x", "times", "points", "pts", "bps", "basis", "kwh", "mwh",
    "litres", "liters", "gallons", "gal", "kl", "sqm", "sqft", "acres", "beds",
    "patients", "visits", "stores", "skus", "aircraft", "sectors", "landings",
    "departures", "faculty", "courses", "programs", "programmes", "fte",
})

_DATE_PATTERNS = (
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), ("%Y-%m-%d",)),
    (re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b"), ("%d/%m/%Y", "%m/%d/%Y")),
    (re.compile(r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?,?\s+(\d{4})\b",
                re.IGNORECASE), ("%d %b %Y",)),
    (re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b",
                re.IGNORECASE), ("%b %d %Y",)),
)

_NUMBER = re.compile(
    r"(?<![\w.])"
    r"(?P<open>\()?[ \t]?"
    r"(?P<sign>[-−–](?=[ \t]?[$€£¥₹A-Z]?[ \t]?\d))?[ \t]?"
    r"(?P<pre>(?:US|AU?|CA?|S|HK|NZ|R)?\$|[€£¥₹₩₺₦₪]|\b[A-Z]{3}\b)?[ \t]?"
    r"(?P<sign2>[-−–])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?![\d/])"
    r"(?:[ \t]?(?P<scale>thousands?|millions?|billions?|trillion|bn|mn|mm|mio|tn|lakh|crore)\b"
    r"|(?P<sscale>[kKmMbB])(?![A-Za-z]))?"
    r"[ \t]?(?P<close>\))?"
    r"[ \t]?(?P<pct>%|per[ \t]?cent\b|percent\b|pct\b)?"
    r"(?:[ \t]?(?P<post>\b[A-Z]{3}\b))?"
)


def parse_date(text: str) -> Optional[Tuple[str, int, int]]:
    """The first date in ``text``: (ISO date, start, end) or None."""
    best = None
    for pattern, formats in _DATE_PATTERNS:
        m = pattern.search(text)
        if not m or (best and m.start() >= best[1]):
            continue
        raw = " ".join(m.groups())
        raw = raw.replace("Sept", "Sep").replace(",", "")
        for fmt in formats:
            try:
                value = datetime.strptime(raw.replace("/", " ").replace(".", " "),
                                          fmt.replace("/", " ").replace("-", " ")
                                          if "-" not in raw else fmt).date()
            except ValueError:
                continue
            best = (value.isoformat(), m.start(), m.end())
            break
    return best


def _unit_after(text: str, end: int) -> Tuple[Optional[str], int]:
    m = re.match(r"\s?((?:[A-Za-zµ°][A-Za-z0-9µ°]*)(?:\s?/\s?[A-Za-z]+)?)", text[end:])
    if not m:
        return None, end
    word = m.group(1)
    if word.lower().replace(" ", "") in UNIT_WORDS:
        return word, end + m.end()
    return None, end


def parse_number(text: str, start: int = 0) -> Optional[Dict[str, Any]]:
    """The first number in ``text[start:]`` with its sign, currency, scale,
    percent and unit, or None. Parentheses mean a negative amount."""
    for m in _NUMBER.finditer(text, start):
        num = m.group("num")
        # part of a code or model number ("72-600", "2024-0187"), not a quantity
        if re.match(r"[-/]\d", text[m.end("num"):m.end("num") + 2]) or re.search(
                r"\d[-/]$", text[max(0, m.start("num") - 2):m.start("num")]):
            continue
        try:
            value = float(num.replace(",", ""))
        except ValueError:
            continue
        pre = m.group("pre")
        post = m.group("post")
        currency = None
        if pre:
            if pre in CURRENCY_SYMBOLS:
                currency = CURRENCY_SYMBOLS[pre]
            elif pre in CURRENCY_CODES:
                currency = pre
        if not currency and post in CURRENCY_CODES:
            currency = post
        begin = m.start()
        if pre and not currency and pre not in CURRENCY_SYMBOLS:
            begin = m.start("pre") + len(pre)  # "ATR 72": a word, not a currency
        scale_word = (m.group("scale") or m.group("sscale") or "").lower()
        scale = SCALE_WORDS.get(scale_word, 1.0)
        if m.group("sscale") and not currency and scale_word == "m":
            # A bare "12m" without a currency is metres as often as millions.
            scale = 1.0
            scale_word = ""
        # "(1,120)" in a statement is a negative amount; "Two Million Dollars
        # ($2,000,000)" restates a figure in numerals.
        restated = bool(m.group("open")) and bool(re.search(r"[A-Za-z]\s*$", text[max(0, m.start() - 3):m.start()]))
        negative = bool(m.group("sign") or m.group("sign2")) or bool(
            m.group("open") and m.group("close") and not restated)
        percent = bool(m.group("pct"))
        end = m.end()
        unit = None
        if not percent:
            unit, end = _unit_after(text, m.end())
            if unit is None and m.group("sscale") and scale_word == "":
                unit = m.group("sscale")
        value = value * scale
        if negative:
            value = -value
        return {
            "value": round(value, 10),
            "raw": text[begin:end].strip(),
            "currency": currency,
            "percent": percent,
            "scale": scale if scale != 1.0 else None,
            "unit": "%" if percent else unit,
            "start": begin if begin == m.start() else m.start("num"),
            "end": end,
        }
    return None


def kind_of(number: Dict[str, Any]) -> str:
    if number.get("percent"):
        return "percent"
    if number.get("currency"):
        return "currency"
    unit = (number.get("unit") or "").lower()
    if unit in ("x", "times"):
        return "ratio"
    if unit in {"hours", "hour", "hrs", "hr", "h", "days", "day", "nights", "night",
                "weeks", "week", "months", "month", "years", "year", "yrs",
                "minutes", "minute", "mins", "min"}:
        return "duration"
    return "number"


# ---------------------------------------------------------------------------
# labels
# ---------------------------------------------------------------------------

_LEAD_WORDS = frozenset({
    "the", "our", "its", "their", "his", "her", "a", "an", "this", "that", "these",
    "and", "but", "while", "whereas", "with", "in", "for", "during", "at", "of",
    "which", "whose", "where", "when", "also", "as", "then", "so", "thus", "overall",
})
_CHANGE_WORDS = frozenset({
    "growth", "change", "increase", "decrease", "variance", "delta", "movement",
    "decline", "improvement", "yoy", "vs", "versus",
})
_ID_WORDS = re.compile(
    r"(?:\b(?:no|nos|number|num|id|ref|reference|code|#)\.?\s*$)|#\s*$", re.IGNORECASE)


def normalize_label(label: str) -> str:
    label = re.sub(r"\([^)]*\)", " ", label)
    label = re.sub(r"[^\w%&/ ]+", " ", label.lower())
    return re.sub(r"\s+", " ", label).strip()


def _label_scale(label: str) -> Tuple[Optional[float], Optional[str], bool]:
    """Scale, currency and percent stated in a label's parenthetical:
    ``Revenue (USD m)``, ``Assets (in thousands)``, ``Yield (%)``."""
    scale = None
    currency = None
    percent = False
    for inner in re.findall(r"\(([^)]*)\)", label):
        low = inner.lower()
        if re.search(r"\d", low.replace("000", "")):
            continue  # "Sales tax (8.25%)": a rate in the label, not the value's unit
        if "%" in low or "percent" in low:
            percent = True
        for word, factor in SCALE_WORDS.items():
            if len(word) > 1 and re.search(rf"\b{re.escape(word)}\b", low):
                scale = factor
        if re.search(r"'000|000s|\b000\b", low):
            scale = 1e3
        for code in re.findall(r"\b[A-Z]{3}\b", inner):
            if code in CURRENCY_CODES:
                currency = code
        for sym, code in CURRENCY_SYMBOLS.items():
            if sym in inner:
                currency = code
        if re.search(r"\b[mM]\b", inner) and (currency or "$" in inner):
            scale = 1e6
        if re.search(r"\b[kK]\b", inner) and (currency or "$" in inner):
            scale = 1e3
    return scale, currency, percent


def _clean_label(label: str) -> str:
    label = re.sub(r"^\s*(?:[-*•·▪◦>]+|\d{1,2}[.)]|[a-z][.)])\s*", "", label)
    label = label.strip(" \t:=.-–—|")
    return re.sub(r"\s+", " ", label)


def _plausible_label(label: str) -> bool:
    if not label or len(label) > 90 or not re.search(r"[A-Za-z]{2}", label):
        return False
    words = label.split()
    return 1 <= len(words) <= 10


# ---------------------------------------------------------------------------
# document-level scale ("in thousands", "USD '000")
# ---------------------------------------------------------------------------

_DOC_SCALE = (
    # "(Amounts in USD thousands)", "all figures in millions", "(in thousands of euros)"
    re.compile(r"(?:amounts?|figures?|all\s+(?:amounts|figures)|expressed|stated|presented|shown)\s+"
               r"(?:are\s+)?(?:stated\s+|expressed\s+|shown\s+|presented\s+)?in\s+"
               r"(?:(?P<cur>[A-Z]{3}|US\$|\$|€|£)\s*)?(?P<scale>thousands|millions|billions|'000s?|000s)\b",
               re.IGNORECASE),
    # "(in millions)", "($ in thousands)", "(in thousands of U.S. dollars)"
    re.compile(r"\(\s*(?:(?P<cur>[A-Z]{3}|US\$|\$|€|£)\s+)?in\s+(?P<scale>thousands|millions|billions)\b",
               re.IGNORECASE),
    # "(GBP '000)", "(USD m)", "(€m)", "(£000)", "USD'000"
    re.compile(r"(?:\(\s*|\b)(?P<cur>[A-Z]{3}|US\$|\$|€|£)\s*(?P<scale>'000s?|000s?|m|mn|bn|k)\b\s*\)?"),
)


def document_scale(text: str) -> Optional[Dict[str, Any]]:
    head = text[:6000]
    hits = [m for rx in _DOC_SCALE for m in [rx.search(head)] if m]
    if not hits:
        return None
    m = min(hits, key=lambda h: h.start())
    word = m.group("scale").lower()
    factor = 1e3 if "000" in word or word.startswith("thousand") else SCALE_WORDS.get(word, 1.0)
    if factor == 1.0:
        return None
    cur = m.group("cur")
    currency = CURRENCY_SYMBOLS.get(cur) if cur in CURRENCY_SYMBOLS else (
        cur.upper() if cur and cur.upper() in CURRENCY_CODES else None)
    return {"scale": factor, "currency": currency, "note": m.group(0).strip()}


# ---------------------------------------------------------------------------
# figures: label/value lines, tables, prose
# ---------------------------------------------------------------------------

_KV_LINE = re.compile(
    r"^\s*(?P<label>[^\n:=|\t]{1,90}?)"
    r"(?:\s*[:=]\s*|\t+\s*|\s*\.{3,}\s*|\s{2,}|\s[-–—]\s)"
    r"(?P<value>\S.*?)\s*$"
)
_RESULT_HEADERS = re.compile(
    r"\b(result|results|actual|observed|measured|value|reported|found|outcome|current|this\s+year|cy)\b",
    re.IGNORECASE)
_SPEC_HEADERS = re.compile(
    r"\b(spec|specification|limit|limits|target|budget|plan|acceptance|criteria|requirement|range|"
    r"reference|prior|previous|last\s+year|py|benchmark|norm|standard)\b", re.IGNORECASE)
_NUMERIC_CELL = re.compile(
    r"^\(?[-−–]?\s?(?:(?:US|A|C|S|HK|NZ|R)?\$|[€£¥₹]|[A-Z]{3}\s)?\s?[-−–]?\d[\d,]*(?:\.\d+)?\)?"
    r"\s?(?:%|[kKmMbB]|bn|mn|million|billion|thousand)?\)?(?:\s?[A-Za-z/µ°]{0,8})?$")
_PERIOD_HEADER = re.compile(r"^(?:FY|CY|Q[1-4]|H[12]|YTD)?\s?'?\d{2,4}[A-Za-z]?$|^(?:FY|CY|YTD|Q[1-4]|H[12])\b",
                            re.IGNORECASE)


def _figure(label: str, number: Dict[str, Any], source: str, context: str,
            doc_scale: Optional[Dict[str, Any]] = None, **extra: Any) -> Dict[str, Any]:
    scale, currency, percent = _label_scale(label)
    value = number["value"]
    applied_scale = None
    if not number.get("percent") and not number.get("scale"):
        factor = scale or (doc_scale["scale"] if doc_scale and source == "table" else None)
        if factor and not (percent or _is_count_label(label)):
            value = value * factor
            applied_scale = factor
    currency = number.get("currency") or currency or (
        doc_scale.get("currency") if doc_scale and applied_scale else None)
    fig = {
        "label": _clean_label(re.sub(r"\s*\([^)]*\)\s*$", "", label)) or _clean_label(label),
        "value": round(value, 10),
        "unit": "%" if (number.get("percent") or percent) else number.get("unit"),
        "currency": currency,
        "kind": "percent" if (number.get("percent") or percent) else kind_of(
            {**number, "currency": currency}),
        "raw": number["raw"],
        "source": source,
        "context": context.strip()[:200],
    }
    if applied_scale:
        fig["scale_applied"] = applied_scale
    fig.update({k: v for k, v in extra.items() if v is not None})
    return fig


def _is_count_label(label: str) -> bool:
    return bool(re.search(
        r"\b(number|no\.|count|headcount|employees|shares|units|rooms|students|patients|"
        r"flights|cycles|hours|days|nights|years|beds|seats|stores|aircraft|ratio|per share|eps)\b",
        label, re.IGNORECASE))


def _cells(line: str) -> Optional[List[str]]:
    if line.count("|") >= 2 or (line.count("|") == 1 and not line.strip().startswith("|")):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        return cells if len(cells) >= 2 else None
    if "\t" in line:
        cells = [c.strip() for c in line.split("\t") if c.strip()]
        return cells if len(cells) >= 2 else None
    parts = [c.strip() for c in re.split(r"\s{2,}", line.strip()) if c.strip()]
    if len(parts) >= 3 and not any(re.match(r"^[A-Za-z][^:]{0,40}:\s*\S", p) for p in parts):
        return parts
    return None


def _is_numeric_cell(cell: str) -> bool:
    return bool(_NUMERIC_CELL.match(cell.strip())) and not parse_date(cell)


def _table_figures(lines: Sequence[str], doc_scale) -> Tuple[List[Dict[str, Any]], set]:
    """Figures from pipe / tab / space-aligned tables; returns the line
    indexes consumed."""
    figures: List[Dict[str, Any]] = []
    used: set = set()
    header: Optional[List[str]] = None
    header_block = -2
    for idx, line in enumerate(lines):
        if not line.strip():
            header = None
            continue
        if re.match(r"^\s*\|?\s*:?-{3,}", line):
            used.add(idx)
            continue
        cells = _cells(line)
        if not cells:
            # A header line of period columns over space-aligned rows.
            tokens = line.split()
            if tokens and all(_PERIOD_HEADER.match(t) for t in tokens) and len(tokens) <= 6:
                header = ["", *tokens]
                header_block = idx
                used.add(idx)
            continue
        numeric = [_is_numeric_cell(c) for c in cells]
        if not any(numeric):
            if header is None or idx - header_block > 1 and len(cells) != len(header):
                header = cells
                header_block = idx
            used.add(idx)
            continue
        label_idx = next((i for i, c in enumerate(cells)
                          if not numeric[i] and re.search(r"[A-Za-z]{2}", c)), None)
        if label_idx is None:
            continue
        label = cells[label_idx]
        values = []
        for i, cell in enumerate(cells):
            if i == label_idx or not numeric[i]:
                continue
            number = parse_number(cell)
            if number is None:
                continue
            head = None
            if header:
                offset = len(header) - len(cells)
                j = i + offset if offset > 0 and i >= label_idx else i
                if 0 <= j < len(header):
                    head = header[j]
            values.append((head, number, cell))
        if not values:
            continue
        chosen = next((v for v in values if v[0] and _RESULT_HEADERS.search(v[0])), None)
        if chosen is None:
            chosen = next((v for v in values if not (v[0] and _SPEC_HEADERS.search(v[0]))), values[0])
        columns = {(h or f"col{n + 1}"): n_["value"] for n, (h, n_, _) in enumerate(values)}
        texts = {header[i] if header and i < len(header) else f"col{i + 1}": c
                 for i, c in enumerate(cells) if i != label_idx and not numeric[i]}
        fig = _figure(label, chosen[1], "table", line, doc_scale,
                      column=chosen[0], columns=columns if len(values) > 1 else None,
                      cells=texts or None)
        figures.append(fig)
        used.add(idx)
        if header is not None and idx - header_block > 60:
            header = None
    return figures, used


_SEGMENT_SPLIT = re.compile(r"(?:\t+|\s{3,}|(?<=[\w%)])[.;]\s+)(?=[A-Z][A-Za-z/&.' ()#-]{1,40}?\s*[:=]\s*\S)")


def _kv_pairs(lines: Sequence[str], skip: set) -> List[Tuple[str, str, str]]:
    pairs = []
    segments = []
    for idx, line in enumerate(lines):
        if idx in skip or not line.strip():
            continue
        # "Manufacturing Date: 14 March 2026     Expiry Date: 13 March 2028"
        parts = _SEGMENT_SPLIT.split(line) if ":" in line or "=" in line else [line]
        segments.extend(part for part in parts if part.strip())
    for line in segments:
        m = _KV_LINE.match(line)
        if not m:
            continue
        label = _clean_label(m.group("label"))
        value = m.group("value").strip()
        if not _plausible_label(label) or not value:
            continue
        if re.fullmatch(r"\d[\d,.]*", label):
            continue
        pairs.append((label, value, line))
    return pairs


_PROSE_VERBS = (
    r"(?:was|were|is|are|stood at|came in at|totall?ed|amounted to|reached|of|at|"
    r"equal(?:l?ed)? to|averaged|recorded|reported|achieved|registered|hit|"
    r"(?:rose|increased|grew|climbed|improved|fell|decreased|declined|dropped|slipped|"
    r"went (?:up|down))(?:\s+(?:by\s+)?(?:[^.;]|\.(?=\d)){0,40}?)?\s+to)"
)
_PROSE = re.compile(
    r"(?P<label>(?:(?:[A-Za-z][\w&'’/-]*|&)\s+){0,5}?[A-Za-z][\w&'’/-]*)\s+"
    + _PROSE_VERBS +
    r"\s+(?:approximately\s+|about\s+|around\s+|nearly\s+|almost\s+|over\s+|some\s+|"
    r"a total of\s+|an?\s+)?(?=[($€£¥₹\d-]|[A-Z]{3}\s?\d|(?:US|A|C|S|HK|NZ)\$)",
    re.IGNORECASE,
)
_CHANGE = re.compile(
    r"(?:rose|increased|grew|climbed|improved|fell|decreased|declined|dropped|slipped|up|down)\s+(?:by\s+)?$",
    re.IGNORECASE)


_CLAUSE_BREAK = frozenset({"while", "whereas", "but", "which", "meanwhile", "although",
                           "though", "when", "where", "after", "before", "since"})
_SCALE_TOKENS = frozenset({*SCALE_WORDS, "percent", "per", "cent", "pct"})


def _prose_label(raw: str) -> str:
    raw = re.split(r"[,;:()]", raw)[-1]
    words = raw.split()
    # The label starts after the last number (or its scale word) and after the
    # last clause break: "... to $48.2 million while EBITDA" -> "EBITDA".
    cut = 0
    for i, word in enumerate(words):
        low = word.lower().strip(".")
        if re.search(r"\d", word) or low in _SCALE_TOKENS or low in _CLAUSE_BREAK:
            cut = i + 1
    words = words[cut:]
    while words and words[0].lower() in _LEAD_WORDS:
        words = words[1:]
    while words and words[-1].lower() in _LEAD_WORDS:
        words = words[:-1]
    return " ".join(words)


def _prose_figures(text: str) -> List[Dict[str, Any]]:
    figures = []
    for sentence in re.split(r"(?<=[.!?;])\s+(?=[A-Z(\"“])|\n{2,}", text):
        sentence = sentence.replace("\n", " ")
        for m in _PROSE.finditer(sentence):
            label = _prose_label(m.group("label"))
            if not _plausible_label(label) or len(label.split()) > 6:
                continue
            number = parse_number(sentence, m.end())
            if number is None or number["start"] - m.end() > 3:
                continue
            between = sentence[m.start("label") + len(m.group("label")):m.end()]
            prev = None
            fm = re.search(r"\bfrom\s+", between)
            if fm:
                prev_n = parse_number(between, fm.end())
                prev = prev_n["value"] if prev_n else None
            figures.append(_figure(label, number, "prose", sentence, previous=prev))
    return figures


def extract_figures(text: str) -> List[Dict[str, Any]]:
    """Every labelled number and date the document states: lines, tables,
    prose. Each figure: label, value, unit, currency, kind, raw, source,
    context (and the columns of a table row)."""
    if not text:
        return []
    doc_scale = document_scale(text)
    lines = text.splitlines()
    figures, used = _table_figures(lines, doc_scale)
    for label, value, line in _kv_pairs(lines, used):
        date = parse_date(value)
        number = parse_number(value)
        first = value.split()[0] if value.split() else ""
        if date and (number is None or date[1] <= number["start"]):
            figures.append({"label": label, "value": date[0], "unit": None, "currency": None,
                            "kind": "date", "raw": value[date[1]:date[2]], "source": "line",
                            "context": line.strip()[:200]})
            continue
        if number is None or number["start"] > 0 and not re.match(
                r"^(?:approx(?:imately)?\.?|about|c\.|ca\.|~|≈|<|>|≤|≥|up to|at least|over|under)\s*$",
                value[:number["start"]].strip(), re.IGNORECASE) and value[:number["start"]].strip():
            continue
        if re.search(r"[A-Za-z]", first) and re.search(r"\d", first) and not re.fullmatch(
                r"[-−(]?(?:[$€£¥₹]|[A-Z]{3})?\d[\d,.]*(?:[kKmMbB]|bn|mn)?\)?%?", first):
            continue  # a code, not a quantity
        if re.match(r"^[\d]+[-/][\d]+[-/]", value):
            continue
        figures.append(_figure(label, number, "line", line, doc_scale))
    figures.extend(_prose_figures(text))
    # an identifier's digits are not a quantity
    figures = [f for f in figures if not _ID_LABEL.search(f["label"])]
    return _dedupe_figures(figures)


_ID_LABEL = re.compile(
    r"(?i)(?:\b(?:no|nos|number|num|id|ref|reference|code|mrn|npi|ssn|ein|tin|iban|swift|bic|account|acct|"
    r"phone|tel|telephone|fax|mobile|zip|postcode|postal code|isin|cusip|lei|sku|upc|ean|gtin|msn|esn|p/n|s/n|"
    r"registration|reg)\.?|#)\s*$")


def _dedupe_figures(figures: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    out = []
    for fig in figures:
        key = (normalize_label(fig["label"]), str(fig["value"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(fig)
    return out


def text_pairs(text: str) -> List[Tuple[str, str]]:
    """Label/value pairs whose value is text (names, codes, verdicts)."""
    lines = (text or "").splitlines()
    out = []
    for label, value, _ in _kv_pairs(lines, set()):
        out.append((label, value))
    for line in lines:
        cells = _cells(line)
        if cells and len(cells) == 2 and not any(_is_numeric_cell(c) for c in cells):
            out.append((_clean_label(cells[0]), cells[1]))
    return out


# ---------------------------------------------------------------------------
# metric resolution against a domain's vocabulary
# ---------------------------------------------------------------------------

_QUALIFIERS = frozenset({
    "total", "net", "reported", "group", "consolidated", "annual", "overall", "average",
    "avg", "fy", "ytd", "mtd", "year", "full", "period", "current", "actual", "final",
    "adjusted", "underlying", "headline", "monthly", "quarterly", "daily", "cumulative",
    "observed", "measured", "result", "rate", "ratio", "value", "amount", "%", "usd",
})


def _label_score(label: str, synonym: str) -> int:
    nl = normalize_label(label)
    ns = normalize_label(synonym)
    if not nl or not ns:
        return 0
    if nl == ns:
        return 4
    words = nl.split()
    syn = ns.split()
    if any(w in _CHANGE_WORDS for w in words) and not any(w in _CHANGE_WORDS for w in syn):
        return 0
    n = len(syn)
    for i in range(len(words) - n + 1):
        if words[i:i + n] == syn:
            rest = words[:i] + words[i + n:]
            rest = [w for w in rest if not re.fullmatch(r"(?:fy|q[1-4]|h[12])?\d{2,4}", w)]
            if all(w in _QUALIFIERS for w in rest):
                return 3 if not rest else 2
            if i + n == len(words) and len(rest) <= 2:
                return 1
    return 0


_KIND_OK = {
    "percent": ("percent", "number"),
    "currency": ("currency", "number"),
    "number": ("number", "ratio", "currency", "duration", "percent"),
    "count": ("number",),
    "ratio": ("ratio", "number"),
    "duration": ("duration", "number"),
    "date": ("date",),
}


def _fits(fig: Dict[str, Any], kind: str) -> bool:
    if fig["kind"] not in _KIND_OK.get(kind, (fig["kind"],)):
        return False
    if kind == "percent" and fig["kind"] == "number":
        return isinstance(fig["value"], (int, float)) and 0 <= abs(fig["value"]) <= 100
    if kind == "count" and isinstance(fig["value"], float) and not fig["value"].is_integer():
        return False
    return True


_SOURCE_RANK = {"table": 3, "line": 3, "prose": 2, "near": 1}


def find_metric(figures: Sequence[Dict[str, Any]], synonyms: Iterable[str],
                kind: str = "number") -> Optional[Dict[str, Any]]:
    """The document's own statement of a metric: the best-labelled figure of
    the expected kind."""
    best = None
    best_key = None
    for order, fig in enumerate(figures):
        if not _fits(fig, kind):
            continue
        score = max((_label_score(fig["label"], s) for s in synonyms), default=0)
        if not score:
            continue
        key = (score, _SOURCE_RANK.get(fig["source"], 0), -order)
        if best_key is None or key > best_key:
            best, best_key = fig, key
    return best


def find_near(text: str, synonyms: Iterable[str], kind: str = "number") -> Optional[Dict[str, Any]]:
    """A metric stated around its name in running text: ``87.4% occupancy``,
    ``occupancy for the month of 87.4%``, ``1,245 room nights sold``."""
    for synonym in sorted(synonyms, key=len, reverse=True):
        for m in re.finditer(rf"(?<![\w-]){re.escape(synonym)}(?![\w-])", text, re.IGNORECASE):
            # number right before the name (within a few characters)
            before = text[max(0, m.start() - 30):m.start()].rsplit("\n", 1)[-1]
            nb = None
            for cand in _NUMBER.finditer(before):
                nb = cand
            if nb is not None and not before[nb.end():].strip(" \t-of"):
                number = parse_number(before, nb.start())
                if number:
                    fig = _figure(synonym, number, "near", text[max(0, m.start() - 60):m.end() + 60])
                    if _fits(fig, kind):
                        return fig
            # number after the name, same clause
            after = text[m.end():m.end() + 70]
            clause = re.split(r"[.;\n](?!\d)", after)[0]
            number = parse_number(clause)
            if number is None:
                continue
            gap = clause[:number["start"]]
            if re.search(r"\b(?:by|from)\s*$", gap, re.IGNORECASE) or _CHANGE.search(gap):
                to = re.search(r"\bto\s+", clause[number["end"]:])
                if not to:
                    continue
                number = parse_number(clause, number["end"] + to.end())
                if number is None:
                    continue
                gap = ""
            spelled = re.search(r"(?i)\b(?:dollars|euros|pounds(?: sterling)?|dirhams|francs|rupees|yen)\s*\(?\s*$", gap)
            if not spelled and (len(gap.split()) > 6 or re.search(r"[A-Z][a-z]+\s+[A-Z]", gap)):
                continue
            fig = _figure(synonym, number, "near", text[max(0, m.start() - 60):m.end() + 70])
            if _fits(fig, kind):
                return fig
    return None


def metric_entry(name: str, fig: Dict[str, Any]) -> Dict[str, Any]:
    """A metric as the domain blocks report it, read from the document."""
    entry = {
        "name": name,
        "value": fig["value"],
        "unit": fig.get("unit"),
        "currency": fig.get("currency"),
        "source": "document",
        "label": fig["label"],
        "raw": fig.get("raw"),
        "inputs": {},
        "confidence": 0.9 if fig["source"] in ("table", "line") else 0.75,
    }
    if fig.get("previous") is not None:
        entry["previous"] = fig["previous"]
    return {k: v for k, v in entry.items() if v is not None or k in ("value", "inputs")}


def resolve_metrics(text: str, figures: Sequence[Dict[str, Any]],
                    vocabulary: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Each vocabulary metric the document states, read from it."""
    out = {}
    for name, spec in vocabulary.items():
        labels = spec.get("labels") or [name.replace("_", " ")]
        kind = spec.get("kind", "number")
        fig = find_metric(figures, labels, kind) or find_near(text, labels, kind)
        if fig is not None:
            out[name] = metric_entry(name, fig)
    return out


# ---------------------------------------------------------------------------
# identifiers
# ---------------------------------------------------------------------------

_LABELLED_ID = re.compile(
    r"(?P<label>\b[A-Z][A-Za-z/&.'-]*(?: [A-Za-z/&.'-]+){0,3}?) ?"
    r"(?:No\.?|Nos\.|(?i:number|num\.|nos?\.|ref(?:erence)?\.?|id\b|code\b)|#|ID)\s*[:#.]?\s*"
    r"(?P<value>[A-Z0-9][A-Z0-9][A-Z0-9\-/._]{1,38}[A-Z0-9])\b"
)
_ID_LABEL_LINE = re.compile(
    r"^(?P<label>[A-Za-z][A-Za-z/&.' -]{1,40}?)\s*(?:No\.?|Number|Num\.?|#|ID|Ref(?:erence)?|Code)\.?$",
    re.IGNORECASE)


def _id_key(label: str) -> str:
    key = normalize_label(label)
    key = re.sub(r"\b(?:the|of|a|an|our|your)\b", " ", key)
    key = re.sub(r"\s+", "_", key.strip())
    return f"{key}_number" if key else "reference_number"


def _looks_like_id(value: str) -> bool:
    return bool(re.search(r"\d", value)) and not parse_date(value) and not re.fullmatch(
        r"\d{1,3}(?:,\d{3})*(?:\.\d+)?", value)


def extract_identifiers(text: str,
                        patterns: Sequence[Tuple[str, str, Optional[Callable[[str], bool]]]] = ()
                        ) -> Dict[str, List[str]]:
    """Identifiers the document states: labelled references (``Invoice No.
    INV-2291``, ``Policy Number: ...``) under their own label, and the
    domain's code formats (``patterns``: name, regex, optional validator)."""
    found: Dict[str, List[str]] = {}

    def add(kind: str, value: str, generic: bool = False) -> None:
        value = value.strip().rstrip(".,;:")
        if not value:
            return
        if generic and any(value in bucket for bucket in found.values()):
            return  # already known under the domain's own name
        bucket = found.setdefault(kind, [])
        if value not in bucket:
            bucket.append(value)

    for kind, regex, validator in patterns:
        for m in re.finditer(regex, text):
            value = next((g for g in m.groups() if g), m.group(0)) if m.groups() else m.group(0)
            if validator is None or validator(value):
                add(kind, value)
    for kind, value in _column_identifiers(text):
        add(kind, value, generic=True)
    for m in _LABELLED_ID.finditer(text):
        value = m.group("value")
        if _looks_like_id(value):
            add(_id_key(m.group("label")), value, generic=True)
    for label, value in text_pairs(text):
        if _ID_LABEL_LINE.match(label):
            token = value.split()[0] if value.split() else ""
            token = token.strip(".,;")
            if token and _looks_like_id(token):
                add(_id_key(re.sub(r"\s*(?:No\.?|Number|Num\.?|#|ID|Ref(?:erence)?|Code)\.?$",
                                   "", label, flags=re.IGNORECASE)), token, generic=True)
    return found


_ID_HEADER = re.compile(
    r"(?i)^(?:(?P<acronym>sku|upc|ean|gtin|ndc|isin|cusip|mrn|npi|msn|esn|p/n|s/n|asin|imei|vin)|"
    r"(?P<named>[a-z][a-z /&.'-]{0,30}?)\s*(?:no\.?|number|num\.?|#|id|code|ref(?:erence)?))$")


def _column_identifiers(text: str) -> List[Tuple[str, str]]:
    """Identifiers listed in a table column headed as one (SKU, Lot No., Part #)."""
    out: List[Tuple[str, str]] = []
    header: Optional[List[str]] = None
    for line in text.splitlines():
        if not line.strip():
            header = None
            continue
        if re.match(r"^\s*\|?\s*:?-{3,}", line):
            continue
        cells = _cells(line)
        if not cells:
            continue
        if header is None:
            header = cells if not any(_is_numeric_cell(c) for c in cells) else None
            continue
        if len(cells) != len(header):
            continue
        for head, cell in zip(header, cells):
            m = _ID_HEADER.match(head.strip())
            if not m or not _looks_like_id(cell) or " " in cell.strip():
                continue
            if m.group("acronym"):
                key = m.group("acronym").lower().replace("/", "")
                key = {"pn": "part_number", "sn": "serial_number"}.get(key, key)
            else:
                key = _id_key(m.group("named"))
            out.append((key, cell.strip()))
    return out


# -- check-digit validators used by domain identifier formats ---------------


def luhn_ok(digits: str) -> bool:
    digits = re.sub(r"\D", "", digits)
    if not digits:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def isin_ok(code: str) -> bool:
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}\d", code):
        return False
    expanded = "".join(str(int(c, 36)) for c in code[:-1])
    return luhn_ok(expanded + code[-1])


def iban_ok(code: str) -> bool:
    code = code.replace(" ", "")
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", code):
        return False
    rearranged = code[4:] + code[:4]
    return int("".join(str(int(c, 36)) for c in rearranged)) % 97 == 1


def lei_ok(code: str) -> bool:
    if not re.fullmatch(r"[A-Z0-9]{18}\d{2}", code):
        return False
    return int("".join(str(int(c, 36)) for c in code)) % 97 == 1


def gtin_ok(code: str) -> bool:
    digits = re.sub(r"\D", "", code)
    if len(digits) not in (8, 12, 13, 14):
        return False
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def cusip_ok(code: str) -> bool:
    if not re.fullmatch(r"[0-9A-Z*@#]{8}\d", code) or not re.search(r"\d", code[:8]):
        return False
    total = 0
    for i, ch in enumerate(code[:8]):
        if ch.isdigit():
            v = int(ch)
        elif ch.isalpha():
            v = ord(ch) - 55
        else:
            v = {"*": 36, "@": 37, "#": 38}[ch]
        if i % 2 == 1:
            v *= 2
        total += v // 10 + v % 10
    return (10 - total % 10) % 10 == int(code[8])


def npi_ok(code: str) -> bool:
    return bool(re.fullmatch(r"\d{10}", code)) and luhn_ok("80840" + code)


def cas_ok(code: str) -> bool:
    m = re.fullmatch(r"(\d{2,7})-(\d{2})-(\d)", code)
    if not m:
        return False
    digits = (m.group(1) + m.group(2))[::-1]
    return sum((i + 1) * int(d) for i, d in enumerate(digits)) % 10 == int(m.group(3))


# ---------------------------------------------------------------------------
# named parties
# ---------------------------------------------------------------------------

ORG_SUFFIX = (
    r"(?:Inc\.?|Incorporated|LLC|L\.L\.C\.|Ltd\.?|Limited|LLP|LP|PLC|plc|Corp\.?|Corporation|"
    r"Co\.|Company|GmbH|AG|S\.A\.|SA|S\.p\.A\.|SpA|N\.V\.|NV|B\.V\.|BV|Pty\.?\s+Ltd\.?|Pty|"
    r"SE|SAS|S\.A\.S\.|AB|ASA|Oy|KK|K\.K\.|LLC-FZ|FZE|FZ-LLC|FZCO|WLL|W\.L\.L\.|PJSC|JSC|"
    r"Holdings|Group|Bank|Trust|Partners|Associates|Foundation|University|College|Institute|"
    r"Hospital|Clinic|Airlines?|Airways|Aviation|Pharmaceuticals?|Laboratories|Labs|"
    r"Hotels?|Resorts?|Stores|Retail|Authority|Council|Agency|Ministry|Department|School|"
    r"Academy|Board|Commission|Court|Tribunal)"
)
_NAME_WORD = r"(?:[A-Z][A-Za-z0-9&'’.\-]*|&|and|of|de|du|la|le|the|for|und|y)"
_ORG = re.compile(
    rf"\b(?P<name>(?:[A-Z][A-Za-z0-9&'’.\-]*)(?:[ \t]+{_NAME_WORD}){{0,7}}?(?:[ \t,]+{ORG_SUFFIX})+)(?![A-Za-z])"
)
_DEFINED = re.compile(
    r"(?P<name>[A-Z][A-Za-z0-9&'’.,\- ]{1,90}?)\s*,?\s*\(\s*(?:hereinafter\s+(?:referred\s+to\s+as\s+)?)?"
    r"(?:the\s+)?[\"“'‘](?P<role>[A-Z][A-Za-z ]{1,40})[\"”'’]\s*\)"
)
_BETWEEN = re.compile(
    r"\b(?:by\s+and\s+)?between\s+(?P<a>[A-Z][^;:\n]{2,150}?)\s*,?\s+and\s+(?P<b>[A-Z][^;:\n]{2,150}?)"
    r"(?:[.;,]\s|\s*\(|\s+(?:dated|effective|on|for|whereby|who|which|in\s+relation)\b|$)",
    re.MULTILINE)
_PERSON = re.compile(
    r"^(?:(?:Mr|Mrs|Ms|Miss|Dr|Prof|Capt|Captain|F/O|Hon)\.?\s+)?"
    r"[A-Z][a-zA-Z'’\-]+(?:\s+[A-Z]\.?)*(?:\s+[A-Z][a-zA-Z'’\-]+){1,3}(?:,?\s+(?:Jr|Sr|II|III|MD|PhD|CPA|FCA|ACA|RN|DO|PharmD)\.?)*$")

_ADDRESSED = re.compile(
    r"\b(?i:to the) (?P<role>(?i:shareholders|stockholders|members|board of directors|directors|trustees|"
    r"partners|board of governors|board of trustees|unitholders))(?:\s+(?i:and\s+[a-z ]{3,40}?))?\s+of\s+"
    r"(?P<name>[A-Z][^\n,;:()]{2,90}?)(?=\s*(?:[,;:.(]|\n|$))")
_CAPTION = re.compile(
    r"^\s*(?P<a>[A-Z][^\n]{2,100}?),?\s+(?:v\.|vs\.?|versus)\s+(?P<b>[A-Z][^\n]{2,100}?)[,.]?\s*$",
    re.MULTILINE)

GENERIC_ROLES = (
    "party", "buyer", "seller", "purchaser", "vendor", "supplier", "customer", "client",
    "contractor", "subcontractor", "consultant", "employer", "employee", "lessor", "lessee",
    "landlord", "tenant", "licensor", "licensee", "borrower", "lender", "guarantor",
    "issuer", "company", "counterparty", "agent", "broker", "insurer", "insured",
    "prepared by", "prepared for", "issued by", "issued to", "submitted by", "approved by",
    "reviewed by", "signed by", "authorised by", "authorized by", "on behalf of",
    "bill to", "billed to", "ship to", "sold to", "invoice to", "remit to", "from", "to",
    "owner", "operator", "manufacturer", "distributor", "carrier", "shipper", "consignee",
)


_NAME_STARTERS = frozenset({
    "to", "the", "we", "in", "for", "of", "and", "by", "from", "at", "on", "our", "this", "dear", "re",
    "attn", "attention", "members", "shareholders", "stockholders", "directors", "board", "trustees",
    "partners", "audited", "have", "has", "between", "with", "among", "agreement", "contract", "dated",
    "made", "entered", "into", "is", "are", "was", "were", "a", "an", "as", "that", "said",
})


def _clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", name).strip(" ,.;:\"“”'’()")
    words = name.split(" ")
    if len(words) > 1:
        # "To the Members of Acme Ltd" / "We have audited ... of Acme Ltd" -> "Acme Ltd"
        lead = 0
        while lead < len(words) - 1 and (words[lead].lower() in _NAME_STARTERS or not words[lead][:1].isupper()):
            lead += 1
        if lead:
            words = words[lead:]
        # a sentence before the name: keep the trailing capitalised run
        tail = len(words)
        while tail > 0 and (words[tail - 1][:1].isupper() or words[tail - 1].lower() in ("&", "and", "of", "de", "du", "for")):
            tail -= 1
        if 0 < tail < len(words) and any(w[:1].islower() for w in words[:tail]):
            words = words[tail:]
            while words and words[0].lower() in ("and", "of", "for", "&", "de", "du"):
                words = words[1:]
        name = " ".join(words)
    name = re.sub(r"^(?:the|an?)\s+", "", name, flags=re.IGNORECASE)
    # The defined term or a trailing clause is not part of the name.
    name = re.split(r"\s*\((?:the\s+)?[\"“']|\s+(?:a|an)\s+(?:company|corporation|limited|"
                    r"partnership|bank|entity)\b|\s*,\s+(?:a|an|incorporated|registered|whose|with|having)\b",
                    name, maxsplit=1, flags=re.IGNORECASE)[0]
    name = name.strip(" ,.;:\"“”'’")
    if re.search(r"\b(?:Inc|Corp|Ltd|Co|Bros|Mfg|Intl|Jr|Sr|S\.A|N\.V|B\.V|S\.p\.A|L\.L\.C|P\.C)$", name, re.IGNORECASE):
        name += "."
    return name


def _is_name(name: str) -> bool:
    if not name or len(name) < 3 or len(name) > 120 or not re.match(r"[A-Z]", name):
        return False
    if re.search(r"\d{3,}", name) and not _ORG.search(name):
        return False
    words = name.split()
    if len(words) > 12:
        return False
    return bool(_ORG.fullmatch(name) or _ORG.search(name) or _PERSON.match(name)
                or (len(words) >= 2 and sum(w[:1].isupper() for w in words) >= max(2, len(words) - 2)))


def extract_parties(text: str, roles: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """The named parties of a document: names with their role where the
    document gives one (``Role: Name`` lines, ``between A and B``, defined
    terms ``A ("Seller")``, ``prepared by ...``), and organisations named
    with a legal or institutional form."""
    role_words = sorted({r.lower() for r in (*GENERIC_ROLES, *roles)}, key=len, reverse=True)
    parties: Dict[str, Dict[str, Any]] = {}

    def add(name: str, role: Optional[str], source: str) -> None:
        name = _clean_name(name)
        if not _is_name(name) or name.lower() in role_words:
            return
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        entry = parties.get(key)
        if entry is None:
            entry = parties[key] = {"name": name, "roles": [], "source": source}
        if role:
            role = role.strip().lower()
            if role not in entry["roles"]:
                entry["roles"].append(role)

    for m in _DEFINED.finditer(text):
        name = m.group("name")
        name = re.split(r"\b(?:between|and|by|with|among)\s+", name)[-1]
        add(name, m.group("role"), "defined_term")
    for m in _BETWEEN.finditer(text):
        for part in (m.group("a"), m.group("b")):
            add(part, None, "between")
    role_re = "|".join(re.escape(r) for r in role_words)
    for label, value in text_pairs(text):
        low = label.lower().strip()
        if re.fullmatch(rf"(?:{role_re})(?:\s+(?:name|party|organisation|organization|entity|firm))?", low):
            org = _ORG.match(value)
            name = org.group("name") if org else re.split(r",|\s{2,}|\t", value)[0]
            add(name, low, "labelled")
    for m in re.finditer(rf"\b(?P<role>{role_re})[ \t]*[:\-–]?[ \t]+(?P<name>[A-Z](?:[^\s,;:()]|[ ](?=\S)){{2,80}})",
                         text, re.IGNORECASE):
        if m.group("role").lower() in ("from", "to", "party"):
            continue
        name = m.group("name")
        org = _ORG.match(name)
        if org:
            add(org.group("name"), m.group("role"), "role_phrase")
        elif _PERSON.match(_clean_name(name)):
            add(name, m.group("role"), "role_phrase")
    for m in _ADDRESSED.finditer(text):
        org = _ORG.match(text, m.start("name"))
        name = org.group("name") if org and org.end() >= m.end("name") else m.group("name")
        add(name, m.group("role").lower(), "addressed")
    for m in _CAPTION.finditer(text):
        add(m.group("a"), None, "caption")
        add(m.group("b"), None, "caption")
    name_then_role = re.compile(
        rf"^\s*(?P<name>[A-Z][^,\n]{{2,60}}),\s+(?:[A-Za-z.]+\s+){{0,4}}(?P<role>{role_re})\s*$",
        re.IGNORECASE | re.MULTILINE)
    for m in name_then_role.finditer(text):
        if m.group("role").lower() not in ("from", "to", "party") and m.group("name")[:1].isupper():
            add(m.group("name"), m.group("role"), "signature")
    role_line = re.compile(rf"^\s*(?P<role>{role_re})s?\s*[,.;]?\s*$", re.IGNORECASE)
    lines = text.splitlines()
    # "Bill To:" / "SELLER:" on its own line, the name on the next one
    role_heading = re.compile(rf"^\s*(?P<role>{role_re})\s*:\s*$", re.IGNORECASE)
    for i, line in enumerate(lines[:-1]):
        rm = role_heading.match(line)
        if rm:
            nxt = next((l for l in lines[i + 1:i + 3] if l.strip()), "")
            org = _ORG.match(nxt.strip())
            add(org.group("name") if org else re.split(r",|\s{2,}|\t", nxt.strip())[0],
                rm.group("role").lower(), "labelled")
    for i, line in enumerate(lines[:-1]):
        rm = role_line.match(lines[i + 1])
        if rm and line.strip() and not role_line.match(line) and rm.group("role").lower() not in ("from", "to", "party"):
            add(line.strip().rstrip(","), rm.group("role"), "role_line")
    sign_role = re.compile(rf"^\s*(?:[A-Za-z ,&]*?\b)?(?P<role>{role_re})\b[A-Za-z ,&]*$", re.IGNORECASE)
    for m in _ORG.finditer(text):
        if re.match(r"\s+v\.?\s", text[m.end():m.end() + 5]) or re.search(
                r"\bv\.?\s+$", text[max(0, m.start() - 5):m.start()]):
            continue  # a case name in a citation, not a party to this document
        # A signature block names the role on the line under the name.
        role = None
        line_end = text.find("\n", m.end())
        if line_end != -1 and not text[m.end():line_end].strip():
            nxt = text[line_end + 1:].split("\n", 1)[0]
            rm = sign_role.match(nxt) if len(nxt) < 80 else None
            if rm and rm.group("role").lower() not in ("from", "to", "party"):
                role = rm.group("role")
        add(m.group("name"), role, "organisation")
    # "Acme Holdings" and "Acme Holdings PLC" are one party.
    keys = sorted(parties, key=len, reverse=True)
    for short in list(keys):
        for long in keys:
            if long != short and long.startswith(short) and short in parties and long in parties:
                merged = parties[long]
                for role in parties[short]["roles"]:
                    if role not in merged["roles"]:
                        merged["roles"].append(role)
                del parties[short]
                break
    out = []
    for entry in parties.values():
        out.append({"name": entry["name"], "role": entry["roles"][0] if entry["roles"] else None,
                    "roles": entry["roles"], "source": entry["source"]})
    return out[:40]


# ---------------------------------------------------------------------------
# conclusions
# ---------------------------------------------------------------------------


_ABBREV = re.compile(r"(?:\b(?:No|Nos|v|vs|Inc|Corp|Ltd|Co|Dr|Mr|Mrs|Ms|St|Hon|Jr|Sr|Art|Sec|para|e\.g|i\.e|al|cf|U\.S|S\.Ct|F|Supp|approx|Fig|Ref|Vol|pp?)\.|\b[A-Z]\.)$")


def split_sentences(text: str) -> List[str]:
    """Sentences and lines of a document, not split after "No.", "v.", "Inc."."""
    out: List[str] = []
    for block in re.split(r"\n+", text or ""):
        pieces = re.split(r"(?<=[.!?])\s+", block)
        current = ""
        for piece in pieces:
            current = f"{current} {piece}".strip() if current else piece
            if not _ABBREV.search(current):
                out.append(current.strip())
                current = ""
        if current.strip():
            out.append(current.strip())
    return [s for s in out if s]


def classify_conclusion(text: str, rules: Sequence[Dict[str, Any]],
                        flags: Sequence[Tuple[str, str]] = ()) -> Optional[Dict[str, Any]]:
    """The conclusion a document states, from the domain's standard wording.

    ``rules`` are tried in order (the most specific/severe first, so a
    negated or qualified statement is not read as a clean one); each has a
    ``category``, a ``label`` and ``patterns`` (regexes). The answer carries
    the sentence that states it, and any ``flags`` (name, regex) the text
    also raises (e.g. a going-concern uncertainty)."""
    if not text:
        return None
    sentences = split_sentences(text)
    for rule in rules:
        hits = [s for s in sentences
                if any(re.search(p, s, re.IGNORECASE) for p in rule["patterns"])]
        if not hits:
            continue
        statement = next((s for s in hits if len(s.split()) >= 6 and not s.isupper()),
                         next((s for s in hits if len(s.split()) >= 6), hits[0]))
        raised = [name for name, fx in flags if re.search(fx, text, re.IGNORECASE)]
        return {
            "category": rule["category"],
            "label": rule.get("label", rule["category"]),
            "statement": statement[:400],
            "flags": raised,
        }
    return None


def document_facts(text: str, *, metrics: Optional[Dict[str, Dict[str, Any]]] = None,
                   identifier_patterns: Sequence = (), party_roles: Iterable[str] = (),
                   conclusion_rules: Sequence[Dict[str, Any]] = (),
                   conclusion_flags: Sequence[Tuple[str, str]] = ()) -> Dict[str, Any]:
    """All of the above for one document."""
    figures = extract_figures(text)
    return {
        "key_figures": figures,
        "metrics": resolve_metrics(text, figures, metrics or {}),
        "identifiers": extract_identifiers(text, identifier_patterns),
        "parties": extract_parties(text, party_roles),
        "conclusion": classify_conclusion(text, conclusion_rules, conclusion_flags)
        if conclusion_rules else None,
    }
