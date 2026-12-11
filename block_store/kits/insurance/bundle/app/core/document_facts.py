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
    "c", "f", "°c", "°f", "degc", "degf", "celsius", "fahrenheit", "bpm", "/min", "breaths",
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
    r"(?!\d|/\d)"
    r"(?:[ \t]?(?P<scale>thousands?|millions?|billions?|trillion|bn|mn|mm|mio|tn|lakh|crore)\b"
    r"|(?P<sscale>[kKmMbB])(?![A-Za-z]))?"
    r"[ \t]?(?P<close>\))?"
    r"[ \t]?(?P<pct>%|per[ \t]?cent\b|percent\b|pct\b)?"
    r"(?:[ \t]?(?P<post>\b[A-Z]{3}\b))?"
)


_UNITS_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
                "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS_WORDS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
#: A count written in words, up to ninety-nine: "eleven", "twenty-three".
COUNT_WORD = (r"(?:(?:" + "|".join(_TENS_WORDS[2:]) + r")(?:[- ](?:" + "|".join(_UNITS_WORDS[1:10]) + r"))?|"
              + "|".join(sorted(_UNITS_WORDS[1:], key=len, reverse=True)) + r")")


def count_value(word: str) -> Optional[int]:
    """The value of a count written in digits or words ("14", "1,612",
    "eleven", "twenty-three"), or None."""
    word = word.strip().lower()
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+|\d+", word):
        return int(word.replace(",", ""))
    parts = re.split(r"[- ]", word)
    if len(parts) == 1 and parts[0] in _UNITS_WORDS:
        return _UNITS_WORDS.index(parts[0])
    if parts[0] in _TENS_WORDS[2:] and (len(parts) == 1 or len(parts) == 2 and parts[1] in _UNITS_WORDS[1:10]):
        return _TENS_WORDS.index(parts[0]) * 10 + (_UNITS_WORDS.index(parts[1]) if len(parts) == 2 else 0)
    return None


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


#: What a value is stated per: "$229 per night", "7.4 hrs/day", "$185 per
#: credit hour", "780 kg/hr", "500 mg/day".
_PER = re.compile(r"[ \t]?(?:/|\bper\b|\ba\b(?=[ \t]+(?:day|night|week|month|year|hour)\b))[ \t]?"
                  r"(?P<per>(?:[A-Za-z][A-Za-z.\-]*)(?:[ \t](?:hour|night|day|unit|student|room|seat|"
                  r"passenger|flight|aircraft|tablet|dose|patient|bed|credit|share|kg|km|mile|hr|h)s?\b)?)")


def _unit_after(text: str, end: int) -> Tuple[Optional[str], int]:
    m = re.match(r"\s?((?:[A-Za-zµ°][A-Za-z0-9µ°]*)(?:\s?/\s?[A-Za-z][A-Za-z0-9.]*(?:\.\d+(?:m2)?)?)?)", text[end:])
    if not m:
        return None, end
    word = m.group(1)
    # a sentence's full stop is not part of the unit ("glucose 212 mg/dL.")
    stop = len(word) - len(word.rstrip("."))
    word, consumed = word[:len(word) - stop], m.end() - stop
    low = word.lower().replace(" ", "")
    if low in UNIT_WORDS:
        return word, end + consumed
    base = low.split("/", 1)[0]
    if "/" in low and (base in UNIT_WORDS or re.fullmatch(r"(?:[mµuμn]?mol|[mµunk]?g|[mµud]?l|iu|u|mmol|mg|ml)", base)):
        return word, end + consumed  # a rate or concentration: "hrs/day", "mg/dL", "umol/L"
    return None, end


def _per_after(text: str, end: int) -> Tuple[Optional[str], int]:
    """The denominator a value is stated per, right after it."""
    m = _PER.match(text, end)
    if not m:
        return None, end
    per = m.group("per").strip(" .")
    if not per:
        return None, end
    return per, m.end()


def parse_number(text: str, start: int = 0) -> Optional[Dict[str, Any]]:
    """The first number in ``text[start:]`` with its sign, currency, scale,
    percent and unit, or None. Parentheses mean a negative amount."""
    for m in _NUMBER.finditer(text, start):
        num = m.group("num")
        # part of a code or model number ("72-600", "2024-0187"), not a quantity
        if re.match(r"[-/]\d", text[m.end("num"):m.end("num") + 2]) or re.search(
                r"\d[-/]$", text[max(0, m.start("num") - 2):m.start("num")]):
            continue
        # the leading digit of a hyphenated mark ("5Y-KQM", "9H-AEL", "4X-EKB"),
        # not a quantity followed by a unit
        if re.match(r"[A-Z]{1,2}-[A-Z][A-Z0-9]{1,4}\b", text[m.end("num"):m.end("num") + 10]):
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
        per = None
        if unit is None or "/" not in unit:
            per, end = _per_after(text, end)
        elif not re.fullmatch(r"(?i)(?:[mdµu]?l|dl|ml|[mk]?g|m2|1\.73\s?m2|kg|cm|mm)", unit.split("/", 1)[1]):
            per = unit.split("/", 1)[1]  # a rate ("hrs/day"), not a concentration ("mmol/L")
        value = value * scale
        if negative:
            value = -value
        out = {
            "value": round(value, 10),
            "raw": text[begin:end].strip(),
            "currency": currency,
            "percent": percent,
            "scale": scale if scale != 1.0 else None,
            "unit": "%" if percent else unit,
            "start": begin if begin == m.start() else m.start("num"),
            "end": end,
        }
        if per:
            out["per"] = per
        return out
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
    if number.get("per"):
        fig["per"] = number["per"]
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
        if header and len(header) == len(cells):
            # Metric names in the header row: each value is the figure its
            # column names ("| Occupancy | ADR |" over "| 81.4% | $214.50 |").
            row_label = cells[label_idx] if label_idx is not None else None
            summary = row_label is None or bool(_SUMMARY_ROW.search(row_label))
            for i, cell in enumerate(cells):
                if i == label_idx or not numeric[i] or not _metric_header(header[i]):
                    continue
                number = parse_number(cell)
                if number is None:
                    continue
                figures.append(_figure(header[i], number, "table" if summary else "table_column",
                                       line, doc_scale, row=row_label))
            used.add(idx)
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


_SUMMARY_ROW = re.compile(r"(?i)^\s*(?:(?:q[1-4]|h[12]|fy\s?'?\d{2,4}|\d{4}|month(?:ly)?|quarter(?:ly)?|"
                          r"annual|year|period|fleet|portfolio|group|company|hotel|property|store|all[- ]stores?)\s+)?"
                          r"(?:grand\s+)?(?:total|overall|average|avg\.?|mean|ytd|year[- ]to[- ]date|"
                          r"full[- ]year|fy|all|combined|consolidated|summary)\b")


def _metric_header(head: str) -> bool:
    """A column header that names a metric -- not a period, not a
    result/specification column, not a generic value column."""
    head = (head or "").strip()
    if not head or not re.search(r"[A-Za-z]{2}", head) or _PERIOD_HEADER.match(head):
        return False
    if re.fullmatch(r"(?i)(?:fy|cy|q[1-4]|h[12]|ytd)?\s?'?\d{2,4}(?:\s*[-/]\s*\d{2,4})?\s*[A-Za-z]{0,3}|"
                    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*'?\d{0,4}|"
                    r"(?:q[1-4]|h[12]|fy|cy)\s*'?\d{2,4}", head):
        return False
    if _RESULT_HEADERS.fullmatch(head.lower().strip()) or _SPEC_HEADERS.search(head):
        return False
    if re.fullmatch(r"(?i)(?:value|values|amount|amounts|figure|figures|no\.?|#|qty|quantity|count|units?|"
                    r"total|change|var(?:iance)?|%|% change|notes?|ref|line|item|row|col(?:umn)?\s*\d*)", head):
        return False
    return _plausible_label(head)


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
    r"(?:(?:was|were|is|are)(?:\s+(?:estimated|calculated|measured|recorded|reported|found|noted|documented|"
    r"assessed|scored|confirmed|determined))?(?:\s+(?:at|as|to be))?|"
    r"(?:estimated|calculated|measured|scored|assessed)(?:\s+(?:at|as))?|came back(?:\s+(?:at|as))?|"
    r"stood at|came in at|totall?ed|amounted to|reached|of|at|"
    r"equal(?:l?ed)? to|averaged|recorded|reported|achieved|registered|hit|"
    r"(?:rose|increased|grew|climbed|improved|fell|decreased|declined|dropped|slipped|"
    r"went (?:up|down))(?:\s+(?:by\s+)?(?:[^.;]|\.(?=\d)){0,40}?)?\s+to)"
)
_PROSE = re.compile(
    r"(?P<label>(?:(?:[A-Za-z][\w&'’/-]*|\d{1,3}-[A-Za-z]+|&|\([A-Za-z][A-Za-z0-9&/-]{1,9}\))\s+){0,5}?"
    r"(?:[A-Za-z][\w&'’/-]*|\([A-Za-z][A-Za-z0-9&/-]{1,9}\)))\s+"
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
    # "Guest satisfaction score (GSS)": the abbreviation names the same thing
    raw = re.sub(r"\s*\([A-Za-z][A-Za-z0-9&/-]{1,9}\)\s*$", "", raw)
    raw = re.split(r"[,;:()]", raw)[-1]
    words = raw.split()
    # The label starts after the last number (or its scale word) and after the
    # last clause break: "... to $48.2 million while EBITDA" -> "EBITDA".
    cut = 0
    for i, word in enumerate(words):
        low = word.lower().strip(".")
        if re.fullmatch(r"\d{1,3}-(?:year|month|week|day|hour|minute)s?", low):
            continue  # "Framingham 10-year risk": a qualifier of the label, not a figure
        if re.search(r"\d", word) or low in _SCALE_TOKENS or low in _CLAUSE_BREAK or (
                low in UNIT_WORDS and len(low) > 2 and i < len(words) - 1):
            # "... 180,000 tablets and the actual yield": the label starts
            # after the quantity's unit
            cut = i + 1
    words = words[cut:]
    while words and words[0].lower() in _LEAD_WORDS:
        words = words[1:]
    while words and words[-1].lower() in _LEAD_WORDS:
        words = words[:-1]
    return " ".join(words)


def _after_period_word(text: str, start: int) -> bool:
    """Whether the number at ``start`` follows a word that makes it a period
    ("in", "during", "for", "throughout", "since", a month, "FY", "Q3"...)."""
    return bool(re.search(r"(?i)\b(?:" + _MONTH_NAME + r"|q[1-4]|h[12]|fy|cy|year|in|for|during|throughout|over|"
                          r"across|through|since|until|till|as\s+(?:at|of))\s*'?$", text[max(0, start - 40):start]))


def _year_of_period(text: str, start: int) -> bool:
    """Whether a four-digit calendar year starting at ``start`` names a
    period ("during 2031", "in FY2030") rather than counting something."""
    return bool(re.match(r"(?:19|20)\d{2}(?![\d,.])", text[start:start + 5])) and _after_period_word(text, start)


def _starts_date(text: str, start: int) -> bool:
    """Whether a date starts at ``start`` ("31 December 2024", "12/03/2025")."""
    date = parse_date(text[start:start + 40])
    return bool(date) and date[1] == 0


#: A count stated with what happened to it: "22 flights were cancelled",
#: "of these, 9 were diverted" (label "cancelled flights", "diverted").
_PASSIVE_COUNT = re.compile(
    r"(?<![\w.,/-])(?P<n>\d{1,3}(?:,\d{3})+|\d+)\s+(?P<noun>(?:[a-z][a-z-]*\s+){0,2}?)"
    r"(?P<aux>(?:were|was|had been|have been|has been|got)\s+(?:also\s+|subsequently\s+|later\s+)?)?"
    r"(?P<verb>[a-z]{3,}ed)\b")
#: A quantity stated as what was done: "the fleet consumed 3,870,000 kg of
#: fuel", "the airline cancelled 22 flights" (label "fuel consumed",
#: "flights cancelled").
_IRREGULAR_PAST = r"sold|bought|flew|flown|made|sent|spent|paid|won|lost|built|held|kept|gave|took|ran|drew|wrote|grew"
_ACTIVE_COUNT = re.compile(
    r"\b(?P<verb>[a-z]{3,}ed|" + _IRREGULAR_PAST + r")\s+(?:a total of\s+|approximately\s+|about\s+|some\s+|nearly\s+)?"
    r"(?=\d)(?P<number>[\d,.]+(?:\s*(?:million|billion|thousand|m|bn|k))?)\s*"
    r"(?:(?P<unit>[a-zA-Z]{1,6})\s+of\s+)?(?P<noun>[a-z][a-z-]+(?:\s+[a-z][a-z-]+)?)")
#: A count stated as what its items were or had: "3 were technical
#: cancellations", "21 suffered technical delays" (label "technical
#: cancellations", "technical delays").
_COUNT_IS = re.compile(
    r"(?<![\w.,/-])(?P<n>\d{1,3}(?:,\d{3})+|\d+)\s+(?:of (?:them|these|those|which)\s+)?"
    r"(?:were|was|had|suffered|experienced|incurred|involved|saw|recorded|logged|registered)\s+"
    r"(?:a\s+|an\s+)?(?P<noun>[a-z][a-z-]+(?:\s+[a-z][a-z-]+){0,2})")
#: A count stated with when it happened against its schedule: "3,312
#: departed on time", "212 flights arrived late" (label "departed on
#: time", "flights arrived late").
_TIMELY_COUNT = re.compile(
    r"(?<![\w.,/-])(?P<n>\d{1,3}(?:,\d{3})+|\d+)\s+(?P<noun>(?:[a-z][a-z-]*\s+){0,2}?)"
    r"(?:were\s+|was\s+)?(?P<verb>[a-z]{3,}ed|ran|were|was|left)\s+"
    r"(?P<when>on[- ]time|on schedule|late|early|ahead of schedule|behind schedule|delayed)\b")
_NOUN_STOPS = frozenset({"of", "in", "for", "on", "at", "to", "from", "by", "with", "and", "or", "the", "a", "an",
                         "per", "during", "over", "across", "than", "against", "between", "into", "after"})


def _count_label(noun: str, verb: str, passive: bool) -> str:
    words = []
    for word in noun.split():
        if word in _NOUN_STOPS:
            break
        words.append(word)
    noun = " ".join(words)
    if not noun:
        return verb
    if not verb:
        return noun
    return f"{verb} {noun}" if passive else f"{noun} {verb}"


def _event_figures(sentence: str) -> List[Dict[str, Any]]:
    figures = []
    for m in _PASSIVE_COUNT.finditer(sentence):
        number = parse_number(sentence, m.start("n"))
        if number is None or _starts_date(sentence, m.start("n")) or _year_of_period(sentence, m.start("n")):
            continue
        if not m.group("aux"):
            # "1,632 students graduated": the thing counted, then what it did
            noun = _count_label(m.group("noun"), "", passive=False)
            if not noun or noun != m.group("noun").strip():
                continue
            figures.append(_figure(f"{noun} {m.group('verb')}", number, "prose", sentence))
            continue
        label = _count_label(m.group("noun"), m.group("verb"), passive=True)
        figures.append(_figure(label, number, "prose", sentence))
    for m in _TIMELY_COUNT.finditer(sentence):
        number = parse_number(sentence, m.start("n"))
        if number is None or _starts_date(sentence, m.start("n")) or _year_of_period(sentence, m.start("n")):
            continue
        noun = _count_label(m.group("noun"), "", passive=False)
        verb = "" if m.group("verb") in ("were", "was") else m.group("verb")
        when = m.group("when").replace("-", " ")
        label = " ".join(w for w in (noun, verb, when) if w)
        figures.append(_figure(label, number, "prose", sentence))
    for m in _COUNT_IS.finditer(sentence):
        number = parse_number(sentence, m.start("n"))
        if number is None or _starts_date(sentence, m.start("n")) or _year_of_period(sentence, m.start("n")) \
                or re.match(r"[a-z]+ed$", m.group("noun")):
            continue
        label = _count_label(m.group("noun"), "", passive=False).strip()
        if label and not number.get("unit"):
            figures.append(_figure(label, number, "prose", sentence))
    for m in _ACTIVE_COUNT.finditer(sentence):
        number = parse_number(sentence, m.start("number"))
        if number is None or _starts_date(sentence, m.start("number")):
            continue
        label = _count_label(m.group("noun"), m.group("verb"), passive=False)
        if label == m.group("verb"):
            continue
        figures.append(_figure(label, number, "prose", sentence))
    return figures


def _prose_figures(text: str) -> List[Dict[str, Any]]:
    figures = []
    for sentence in re.split(r"(?<=[.!?;])\s+(?=[A-Z(\"“])|\n{2,}", text):
        # a line that ends in a figure ("Current ratio   1.48x") ends there:
        # the next line's words are not part of its label; wrapped prose
        # lines are joined
        sentence = re.sub(r"(?<=\d)((?:[ \t]?(?:%|[xX×]|[A-Za-z/µ°]{1,6}))?)[ \t]*\n", r"\1. ", sentence)
        sentence = sentence.replace("\n", " ")
        for m in _PROSE.finditer(sentence):
            label = _prose_label(m.group("label"))
            if not _plausible_label(label) or len(label.split()) > 6:
                continue
            pressure = _pressure_figure(label, sentence[m.end():m.end() + 24], "prose", sentence)
            if pressure:
                figures.append(pressure)  # "blood pressure was 132/84 mmHg"
                continue
            number = parse_number(sentence, m.end())
            if number is None or number["start"] - m.end() > 3:
                continue
            if _starts_date(sentence, number["start"]):
                continue  # "as at 31 December 2024" states a date, not a figure of 31
            if re.match(r"[ \t]*(?::(?:\s|$)|(?:(?:was|were|is|are|of|=)[ \t]+)?[-(]?\d)", sentence[number["end"]:]):
                continue  # "Apgar at 5 minutes: 9", "... at 5 minutes was 9": the number names the field
            between = sentence[m.start("label") + len(m.group("label")):m.end()]
            prev = None
            fm = re.search(r"\bfrom\s+", between)
            if fm:
                prev_n = parse_number(between, fm.end())
                prev = prev_n["value"] if prev_n else None
            figures.append(_figure(label, number, "prose", sentence, previous=prev))
        figures.extend(_event_figures(sentence))
    return figures


_PRESSURE = re.compile(
    r"(?<![\d/.])(?P<sys>\d{2,3})[ \t]?/[ \t]?(?P<dia>\d{2,3})(?![\d/.])(?:[ \t]?(?P<unit>mm[ \t]?Hg))?",
    re.IGNORECASE)
_PRESSURE_LABEL = re.compile(r"(?i)\b(?:bp|blood pressure|pressure|nibp|abp)\b")


def _pressure_figure(label: str, value: str, source: str, context: str) -> Optional[Dict[str, Any]]:
    """A pressure stated as systolic/diastolic: ``BP 128/76 mmHg``."""
    m = _PRESSURE.match(value.strip())
    if not m or not (m.group("unit") or _PRESSURE_LABEL.search(label)):
        return None
    systolic, diastolic = int(m.group("sys")), int(m.group("dia"))
    if not systolic > diastolic:
        return None
    return {"label": _clean_label(label), "value": f"{systolic}/{diastolic}", "unit": "mmHg",
            "currency": None, "kind": "pressure", "raw": m.group(0), "source": source,
            "context": context.strip()[:200], "systolic": systolic, "diastolic": diastolic}


#: One "name value unit" item of an inline list: ``HbA1c 7.9%``,
#: ``Troponin I peak 42.6 ng/mL``, ``HR 72 bpm``, ``Occ. 81.4%``.
_ITEM = re.compile(
    r"^\s*(?P<name>[A-Za-z][A-Za-z0-9 \-+'’/().%&]{0,48}?)"
    r"(?:\s*[:=]\s*|\s+(?:of|was|is|at|were|are)\s+|\s+)"
    r"(?=(?:approx(?:imately)?\.?\s+|about\s+|~\s?|<\s?|>\s?|≤\s?|≥\s?)?[-−(]?\s?(?:[$€£¥₹]|[A-Z]{3}\s)?\d)")
_ITEM_SPLIT = re.compile(r"\s*;\s*|,\s+(?=[A-Za-z])|\s+\|\s+|\s{3,}")


_PERIOD_WORD = re.compile(
    r"(?i)(?:^|\b)(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|q[1-4]|h[12]|fy|spring|summer|autumn|fall|"
    r"winter|year|quarter)$")


def _item_figures(value: str, line: str, doc_scale, source: str = "line",
                  min_items: int = 1) -> List[Dict[str, Any]]:
    """The figures of an inline list of named values -- a label/value line
    whose value lists several (``Labs: HbA1c 7.9%; LDL 3.4 mmol/L``) or a
    line that is such a list (``BP 128/76 mmHg, HR 72 bpm, SpO2 97%``)."""
    segments = [seg for seg in _ITEM_SPLIT.split(value) if seg.strip()]
    out = []
    for seg in segments:
        m = _ITEM.match(seg)
        if not m:
            continue
        name = _clean_label(m.group("name"))
        if not _plausible_label(name) or len(name.split()) > 6:
            continue
        rest = seg[m.end():]
        pressure = _pressure_figure(name, rest, source, line)
        if pressure:
            out.append(pressure)
            continue
        number = parse_number(seg, m.end())
        if number is None or number["start"] - m.end() > 14:
            continue
        if _PERIOD_WORD.search(name) and re.fullmatch(r"(?:19|20)\d{2}", number["raw"].strip()):
            continue  # "March 2025", "Q2 2025": a period, not a figure
        if re.search(r"[A-Za-z]\d|\d[A-Za-z]{2,}\d", seg[m.end():number["start"]]):
            continue
        tail = seg[number["end"]:].strip()
        if tail and re.match(r"[A-Za-z]", tail) and not re.match(
                r"(?i)(?:on|at|in|for|from|to|with|during|over|after|before|per|x|vs|versus|and|or|"
                r"approx|hrs?|hours?|days?|nights?|months?|years?)\b", tail):
            continue  # "Type 2 diabetes": a name with a number in it, not a value
        out.append(_figure(name, number, source, line, doc_scale))
    if len(out) < min_items or len(out) < len(segments) * 0.5:
        return []
    return out


def extract_figures(text: str) -> List[Dict[str, Any]]:
    """Every labelled number and date the document states: lines, tables,
    prose. Each figure: label, value, unit, currency, kind, raw, source,
    context (and the columns of a table row)."""
    if not text:
        return []
    doc_scale = document_scale(text)
    lines = text.splitlines()
    figures, used = _table_figures(lines, doc_scale)
    kv_lines = set()
    for label, value, line in _kv_pairs(lines, used):
        kv_lines.add(line)
        pressure = _pressure_figure(label, value, "line", line)
        if pressure:
            figures.append(pressure)
            continue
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
                r"[-−(]?(?:[$€£¥₹]|[A-Z]{3})?\d[\d,.]*(?:[kKmMbB]|bn|mn|[xX×])?\)?%?(?:/[A-Za-z]{1,12})?", first):
            continue  # a code, not a quantity (a multiple such as "1.9x" is a quantity)
        if re.match(r"^[\d]+[-/][\d]+[-/]", value):
            continue
        figures.append(_figure(label, number, "line", line, doc_scale))
    # inline lists of named values: in a label/value line's value, or a line
    # that is itself such a list
    for label, value, line in _kv_pairs(lines, used):
        if parse_number(value) is not None and parse_number(value)["start"] == 0:
            continue
        figures.extend(_item_figures(value, line, doc_scale))
    for idx, line in enumerate(lines):
        if idx in used or not line.strip() or line in kv_lines or ":" in line:
            continue
        stripped = re.sub(r"^\s*(?:[-*•·▪◦>]+|\d{1,2}[.)])\s*", "", line)
        if len(_ITEM_SPLIT.split(stripped)) >= 2 and all(
                len(seg.split()) <= 8 for seg in _ITEM_SPLIT.split(stripped) if seg.strip()):
            figures.extend(_item_figures(stripped, line, doc_scale, min_items=2))
    figures.extend(_prose_figures(text))
    # an identifier's digits are not a quantity
    figures = [f for f in figures if not _ID_LABEL.search(f["label"])]
    return _dedupe_figures(figures)


_ID_LABEL = re.compile(
    r"(?i)(?:\b(?:no|nos|number|num|id|ref|reference|code|mrn|npi|ssn|ein|tin|iban|swift|bic|account|acct|"
    r"phone|tel|telephone|fax|mobile|zip|postcode|postal code|isin|cusip|lei|sku|upc|ean|gtin|msn|esn|p/n|s/n|"
    r"registration|reg|room|abn|acn|arbn|nzbn|uen|crn|gstin)\.?|#)\s*$")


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
# labelled lists: "Allergies: Penicillin (anaphylaxis); Sulfa drugs (rash)"
# ---------------------------------------------------------------------------

_BULLET = re.compile(r"^\s*(?:[-*•·▪◦>]+|\d{1,2}[.)]|[a-z][.)])\s+")


def _split_items(value: str) -> List[str]:
    """Split a list on semicolons, and on commas outside parentheses."""
    items: List[str] = []
    depth = 0
    current = ""
    for ch in value:
        if ch in "([":
            depth += 1
        elif ch in ")]" and depth:
            depth -= 1
        if depth == 0 and (ch == ";" or ch == "," and not re.search(r"\d$", current)):
            items.append(current)
            current = ""
            continue
        current += ch
    items.append(current)
    return [i.strip(" .\t") for i in items if i.strip(" .\t")]


def _label_pattern(labels: Iterable[str]) -> str:
    return "|".join(re.escape(lb).replace(r"\ ", r"\s+") for lb in sorted(labels, key=len, reverse=True))


#: Words that make a sentence running prose rather than one more item of a
#: list ("Allergies: latex. Codeine." lists two; "Allergies: latex. The
#: patient was admitted ..." lists one).
_PROSE_WORDS = frozenset({
    "the", "a", "an", "he", "she", "they", "it", "his", "her", "their", "its", "we", "i", "you", "this",
    "that", "these", "those", "there", "was", "were", "is", "are", "has", "had", "have", "will", "would",
    "should", "could", "been", "being", "be", "did", "does", "do", "who", "which", "patient", "pt",
})
#: A "Label:" field's colon (a clock time "08:30" has no space after it).
_FIELD_COLON = re.compile(r"[ \t]*:(?=[ \t]|$)")


#: Words that qualify a list's label ("Admitting Diagnosis", "Home
#: medications", "Known allergies").
_LIST_QUALIFIERS = frozenset({
    "admitting", "admission", "discharge", "principal", "primary", "secondary", "final", "working",
    "differential", "provisional", "home", "current", "active", "known", "drug", "past", "previous", "prior",
    "new", "other", "additional", "chronic", "inpatient", "outpatient", "preoperative", "postoperative",
    "pre-operative", "post-operative", "operative", "presenting", "medication", "food", "outstanding", "key",
})


def _next_label_start(seg: str, known: Optional["re.Pattern[str]"] = None) -> int:
    """Where the next "Label:" begins in a run of text (``len(seg)`` if none).
    A label the reader knows (``known``) is taken whole; otherwise the label
    is the last capitalised word before a field colon outside parentheses,
    with the qualifier words before it -- "... Full Code Allergies: NKDA"
    -> at "Allergies", "... DNR Admitting Diagnosis: ..." -> at "Admitting"."""
    depth = 0
    for i, ch in enumerate(seg):
        if ch in "([":
            depth += 1
        elif ch in ")]" and depth:
            depth -= 1
        elif ch == ":" and depth == 0 and _FIELD_COLON.match(seg, i):
            head = seg[:i].rstrip()
            words = list(re.finditer(r"[^\s]+", head))[-6:]
            # the label's words follow the value's last punctuation
            for k in range(len(words) - 1, -1, -1):
                if re.search(r"[.;,)\]]$", words[k].group(0)):
                    words = words[k + 1:]
                    break
            if not words:
                continue
            start = None
            if known is not None:
                for w in words:
                    if known.fullmatch(head[w.start():]):
                        start = w.start()
                        break
            if start is None:
                caps = [k for k, w in enumerate(words) if re.match(r"[A-Z]", w.group(0))]
                if not caps:
                    continue
                # a run of title-case words ("... NKDA Code Status:") is one
                # label, unless it would take the whole value ("Full Code
                # Allergies:"): then only its last word is
                k = len(words)
                while k > 0 and re.fullmatch(r"[A-Z][a-z][\w'’/-]*", words[k - 1].group(0)):
                    k -= 1
                if k == len(words) or k == 0:
                    k = caps[-1]
                while k > 0 and words[k - 1].group(0).lower() in _LIST_QUALIFIERS:
                    k -= 1
                start = words[k].start()
            else:
                k = next(j for j, w in enumerate(words) if w.start() == start)
                while k > 0 and words[k - 1].group(0).lower() in _LIST_QUALIFIERS:
                    k -= 1
                start = words[k].start()
            if start > 0:
                return start
    return len(seg)


def _list_continues(sentence: str) -> bool:
    """Is a sentence that follows a labelled list one more item of it?"""
    words = re.findall(r"[A-Za-z][\w'’-]*", sentence)
    return (bool(words) and len(sentence.split()) <= 8 and ":" not in sentence
            and not any(w.lower() in _PROSE_WORDS for w in words))


def _inline_value(text: str, start: int, known: Optional["re.Pattern[str]"] = None) -> str:
    """The value of a "Label: ..." that starts at ``start``: up to the end of
    its line, the next "Label:" or the end of the sentence (a following
    sentence that is one more bare item is kept)."""
    line_end = text.find("\n", start)
    seg = text[start:len(text) if line_end < 0 else line_end]
    seg = seg[:_next_label_start(seg, known)]
    pieces = re.split(r"(?<=[.!?])\s+(?=[A-Z(\"“])", seg)
    sentences: List[str] = []
    current = ""
    for piece in pieces:
        current = f"{current} {piece}".strip() if current else piece
        if not _ABBREV.search(current):
            sentences.append(current)
            current = ""
    if current:
        sentences.append(current)
    if not sentences:
        return ""
    value = sentences[0]
    for sentence in sentences[1:]:
        if not _list_continues(sentence.rstrip(" .")):
            break
        value = f"{value.rstrip()} {sentence}"
    return value.strip()


def _split_sentence_items(value: str) -> List[str]:
    """A list's items: semicolons, commas outside parentheses, the full
    stops between items written as sentences ("Latex (hives). Codeine.") and
    the "and" before a list's last item ("latex, codeine and sulfa")."""
    parts: List[str] = []
    current = ""
    for piece in re.split(r"(?<=[A-Za-z)\]]\.)\s+(?=[A-Z(])", value):
        current = f"{current} {piece}" if current else piece
        if not _ABBREV.search(current):
            parts.append(current)
            current = ""
    if current:
        parts.append(current)
    out: List[str] = []
    for part in parts:
        items = _split_items(part)
        if len(items) >= 2:
            last = re.split(r"\s+(?:and|&)\s+(?![^()]*\))", items[-1], maxsplit=1)
            items = items[:-1] + [i for i in last if i.strip()]
        out.extend(items)
    return out


def labelled_items(text: str, labels: Iterable[str],
                   field_labels: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """The items a document lists under one of ``labels``.

    Read from a "Label: item; item (detail)" -- at the start of a line or in
    the middle of a paragraph ("... admitted with dyspnoea. Allergies:
    penicillin (rash), latex. Medications: ..."); the value runs to the end
    of its sentence, the next "Label:" or the end of the line, and the label
    may carry a qualifier ("Secondary Diagnoses", "Known allergies") -- or
    from the lines under a "Label:" heading (bulleted, numbered or plain, up
    to the next blank line or heading). Each item: ``value`` (the text before
    any parenthesis), ``details`` (what the parentheses say), ``label`` (the
    document's own label) and the ``line`` it came from. ``field_labels``
    names the other fields the document may run on after a list (a block's
    other labels), so a value ends where the next of them begins."""
    labels = [lb for lb in labels if lb]
    if not text or not labels:
        return []
    pattern = _label_pattern(labels)
    known = re.compile(rf"(?:{_label_pattern([*labels, *(f for f in field_labels if f)])})\s*", re.IGNORECASE)
    line_re = re.compile(rf"^\s*(?:[-*•]\s*)?(?P<label>(?:[A-Za-z][\w/&-]*\s+){{0,2}}?(?:{pattern}))\s*"
                         rf"(?:[:\-–=]\s*(?P<value>\S.*)?)?$", re.IGNORECASE)
    found: List[Tuple[int, str, List[str], List[str]]] = []
    label_ends = set()
    lines = text.splitlines(keepends=True)
    offsets = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)
    lines = [line.rstrip("\r\n") for line in lines]
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        line_start = offsets[idx]
        m = line_re.match(line)
        idx += 1
        if not m:
            continue
        label = re.sub(r"\s+", " ", m.group("label").strip())
        label_ends.add(line_start + m.end("label"))
        if m.group("value"):
            value = _inline_value(text, line_start + m.start("value"), known)
            raw_items = _split_sentence_items(value)
            source_lines = [line.strip()] * len(raw_items)
        elif re.search(r":\s*$", line) or line.strip().isupper():
            raw_items, source_lines = [], []
            while idx < len(lines):
                nxt = lines[idx]
                if not nxt.strip():
                    if raw_items:
                        break
                    idx += 1
                    continue
                bulleted = bool(_BULLET.match(nxt))
                if not bulleted and (re.search(r":\s*$", nxt) or re.match(r"^\s*[A-Z][\w /&-]{1,40}:\s", nxt)):
                    break  # the next label or heading
                item = _BULLET.sub("", nxt).strip()
                raw_items.append(item)
                source_lines.append(nxt.strip())
                idx += 1
        else:
            continue
        found.append((line_start + m.start("label"), label, raw_items, source_lines))
    # a label in the middle of a line: a paragraph that runs its facts
    # together, or two "Label:" fields on one line
    inline_re = re.compile(rf"(?<![\w-])(?P<label>{pattern})(?:[ \t]*[:=][ \t]*|[ \t]+[-–][ \t]+|"
                           rf"[ \t]+(?:include|includes|included|consist of|consists of|comprise|comprises)[ \t]+)"
                           rf"(?=\S)", re.IGNORECASE)
    for m in inline_re.finditer(text):
        if m.end("label") in label_ends:
            continue
        line_start = text.rfind("\n", 0, m.start()) + 1
        before = text[line_start:m.start()]
        if not before.strip(" \t-*•"):
            continue  # a line's own label: read above
        # qualifier words since the sentence (or field) began: "...
        # stable. Discharge medications: ..."
        lead = before.split()
        qualifiers = []
        while lead and lead[-1].lower() in _LIST_QUALIFIERS and len(qualifiers) < 2:
            qualifiers.insert(0, lead.pop())
        label = " ".join([*qualifiers, m.group("label")])
        value = _inline_value(text, m.end(), known)
        if not value:
            continue
        line_end = text.find("\n", m.end())
        context = text[m.start():len(text) if line_end < 0 else line_end].strip()
        raw_items = _split_sentence_items(value)
        found.append((m.start(), re.sub(r"\s+", " ", label.strip()), raw_items, [context] * len(raw_items)))
    out: List[Dict[str, Any]] = []
    for _, label, raw_items, source_lines in sorted(found, key=lambda f: f[0]):
        for raw, src in zip(raw_items, source_lines):
            details = [d.strip() for d in re.findall(r"\(([^()]*)\)", raw) if d.strip()]
            value = re.sub(r"\s*\([^()]*\)", "", raw).strip(" .,;:-")
            if not value or len(value) > 160:
                continue
            out.append({"label": label, "value": value, "details": details, "line": src[:240]})
    return out


# ---------------------------------------------------------------------------
# metric resolution against a domain's vocabulary
# ---------------------------------------------------------------------------

_QUALIFIERS = frozenset({
    "total", "net", "reported", "group", "consolidated", "annual", "overall", "average",
    "avg", "fy", "ytd", "mtd", "year", "full", "period", "current", "actual", "final",
    "adjusted", "underlying", "headline", "monthly", "quarterly", "daily", "cumulative",
    "observed", "measured", "result", "rate", "ratio", "value", "amount", "%", "usd",
    "peak", "latest", "last", "initial", "baseline", "mean", "median", "closing", "ending",
    "admission", "serum", "plasma", "recorded", "estimated", "calculated", "approximately",
    "per", "day", "night", "unit", "hour", "hours", "level", "levels", "count", "score",
    "achieved", "attained", "realised", "realized", "stated", "q1", "q2", "q3", "q4", "h1", "h2",
})

#: Common abbreviations of label words, so "Avg. daily rate", "Tot. revenue"
#: and "No. of rooms" read as the words a vocabulary names.
_ABBREVIATIONS = {
    "avg": "average", "ave": "average", "tot": "total", "no": "number",
    "num": "number", "nbr": "number", "qty": "quantity", "amt": "amount", "pct": "%",
    "percent": "%", "percentage": "%", "yr": "year", "yrs": "years", "mo": "month",
    "mth": "month", "mths": "months", "hr": "hours", "hrs": "hours",
    "cum": "cumulative", "approx": "approximately", "est": "estimated", "mgmt": "management",
    "dept": "department", "and": "&", "w/": "with", "util": "utilization",
    "utilisation": "utilization", "utilised": "utilized", "enrolment": "enrollment",
    "programme": "program", "programmes": "programs", "behaviour": "behavior",
    "colour": "color", "centre": "center", "litre": "liter", "litres": "liters",
}


def _expand(label: str) -> str:
    return " ".join(_ABBREVIATIONS.get(w, w) for w in label.split())


#: A period a label names by its year: "in 2031", "for FY2030", "during Q2
#: 2029", "as at March 2032". It says when the figure applies; it is neither
#: a qualifier nor the figure itself.
_LABEL_PERIOD = re.compile(
    r"\b(?:(?:as|in|for|during|over|across|through|throughout|at|to|since|until|till)\s+)+(?:the\s+)?"
    r"(?:(?:calendar|financial|fiscal|full)\s+)?(?:year\s+)?(?:(?:q[1-4]|h[12]|fy|cy|jan(?:uary)?|feb(?:ruary)?|"
    r"mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)\s*)?(?:fy|cy)?(?:19|20)\d{2}\b")


def _label_score(label: str, synonym: str) -> int:
    full = _expand(normalize_label(label))
    nl = re.sub(r"\s+", " ", _LABEL_PERIOD.sub(" ", full)).strip()
    ns = _expand(normalize_label(synonym))
    if not nl or not ns:
        return 0
    if nl == ns:
        return 4 if nl == full else 3
    words = nl.split()
    syn = ns.split()
    if (len(words) == len(syn) <= 3 and sorted(words) == sorted(syn)
            and any(re.fullmatch(r"[a-z]{3,}ed", w) for w in words)):
        return 3  # "flights cancelled" is "cancelled flights"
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
    "pressure": ("pressure",),
}


def _fits(fig: Dict[str, Any], kind: str) -> bool:
    if fig["kind"] not in _KIND_OK.get(kind, (fig["kind"],)):
        return False
    if kind == "percent" and fig["kind"] == "number":
        return isinstance(fig["value"], (int, float)) and 0 <= abs(fig["value"]) <= 100
    if kind == "count" and isinstance(fig["value"], float) and not fig["value"].is_integer():
        return False
    return True


_SOURCE_RANK = {"table": 3, "line": 3, "prose": 2, "table_column": 2, "near": 1}


def find_metric(figures: Sequence[Dict[str, Any]], synonyms: Iterable[str],
                kind: str = "number", min_score: int = 1) -> Optional[Dict[str, Any]]:
    """The document's own statement of a metric: the best-labelled figure of
    the expected kind. ``min_score`` 2 accepts only labels that are the
    synonym itself plus qualifiers ("Total rooms" for "rooms", not "Out of
    order rooms")."""
    best = None
    best_key = None
    synonyms = list(synonyms)
    for order, fig in enumerate(figures):
        if not _fits(fig, kind):
            continue
        score = max((_label_score(fig["label"], s) for s in synonyms), default=0)
        if score < max(1, min_score):
            continue
        key = (score, _SOURCE_RANK.get(fig["source"], 0), -order)
        if best_key is None or key > best_key:
            best, best_key = fig, key
    return best


def _containment_order(names: List[str]) -> List[str]:
    """``names`` in their order, each moved after every name containing it."""
    out = list(names)
    changed = True
    while changed:
        changed = False
        for i, name in enumerate(out):
            for j in range(i + 1, len(out)):
                if re.search(rf"(?<![\w-]){re.escape(name.lower())}(?![\w-])", out[j].lower()) \
                        and name.lower() != out[j].lower():
                    out.insert(j, out.pop(i))
                    changed = True
                    break
            if changed:
                break
    return out


#: What may stand between a metric's name and its value in a strict read:
#: a period ("for the month", "in Q1 2026"), a link word and an
#: approximation -- "Block hours for April 2026 totalled 5,320".
_STRICT_GAP = re.compile(
    r"^\s*(?:\([A-Za-z]{2,6}\)\s*)?(?:,?\s*(?:for|in|during|over|across|throughout)\s+(?:the\s+)?"
    r"[A-Za-z0-9 ,'’-]{1,28}?\s*,?)?\s*(?:[:=]|was|were|is|are|of|totall?ed|stood at|came to|came in at|"
    r"amounted to|numbered|reached|reached a total of|at)?\s*"
    r"(?:approximately|approx\.?|about|around|some|nearly|almost|roughly|a total of)?\s*$", re.IGNORECASE)


def _year_names_period(clause: str, number: Dict[str, Any]) -> bool:
    """Whether a number read after a metric's name is a calendar year that
    names the period (or sits in the label before its colon) rather than the
    metric's value: "for March 2026", "in FY 2031", "during 2030",
    "in 2029:"."""
    if not re.fullmatch(r"'?(?:19|20)\d{2}", number["raw"].strip()):
        return False
    if _after_period_word(clause, number["start"]):
        return True
    # "Flight hours 2031: 4,015", "Revenue, 2030 -- 1.2m": a year in the label
    return bool(re.match(r"\s*\)?\s*(?:[:=]|[-–—]{1,2}\s)", clause[number["end"]:]))


def find_near(text: str, synonyms: Iterable[str], kind: str = "number",
              strict: bool = False) -> Optional[Dict[str, Any]]:
    """A metric stated around its name in running text: ``87.4% occupancy``,
    ``occupancy for the month of 87.4%``, ``1,245 room nights sold``.

    ``strict`` reads only the number written right before the whole name
    ("4,410 scheduled departures") or the name, a period and a link word
    before the number ("Scheduled departures for April were 4,410") -- for
    names that a longer label can contain ("departures" in "technical
    departures delayed").

    Names are tried in the order given (the caller's preference: "block
    hours" before "flight hours"), except that a name contained in another
    is tried after it ("total revenue" before "revenue")."""
    for synonym in _containment_order(list(synonyms)):
        for m in re.finditer(rf"(?<![\w-]){re.escape(synonym)}(?![\w-])", text, re.IGNORECASE):
            # number right before the name (within a few characters)
            before = text[max(0, m.start() - 30):m.start()].rsplit("\n", 1)[-1]
            nb = None
            for cand in _NUMBER.finditer(before):
                nb = cand
            if nb is not None and re.fullmatch(r"(?:19|20)\d{2}", nb.group(0).strip()) and re.search(
                    r"(?i)(?:^|\b(?:" + _MONTH_NAME + r"|fall|autumn|spring|summer|winter|fy|cy|the|in|of|for|"
                    r"since|from|by|our|its|their|this|that))\s*'?$", before[:nb.start()].rstrip()):
                nb = None  # "the fall 2019 entering cohort": a year names the cohort, it does not count it
            if nb is not None and not before[nb.end():].strip(" \t-of"):
                number = parse_number(before, nb.start())
                if number:
                    fig = _figure(synonym, number, "near", text[max(0, m.start() - 60):m.end() + 60])
                    if _fits(fig, kind):
                        return fig
            # number after the name, same clause
            after = text[m.end():m.end() + 70]
            clause = re.split(r"[.;\n](?!\d)", after)[0]
            if kind == "pressure":
                link = re.match(r"(?i)\s*(?:[:=]|was|is|of|at|measured at|recorded at|reading of)?\s*", clause)
                fig = _pressure_figure(synonym, clause[link.end():], "near",
                                       text[max(0, m.start() - 60):m.end() + 70])
                if fig is not None:
                    return fig
                continue
            number = parse_number(clause)
            # "occupancy for March 2026 was 87%", "block hours in 2031: 4,015",
            # "hours flown during 2030 totalled ...": the year names the period
            # (or is part of the label before its colon); it is not the value
            while number is not None and _year_names_period(clause, number):
                number = parse_number(clause, number["end"])
            if number is None or _starts_date(clause, number["start"]):
                continue
            gap = clause[:number["start"]]
            if strict and not _STRICT_GAP.match(gap):
                continue
            if strict and re.search(r"[\w-]", text[max(0, m.start() - 2):m.start()].strip()[-1:] or ""):
                # "technical cancellations: 6" is not "cancellations": a
                # qualifier written before the name makes another metric
                lead = re.findall(r"[A-Za-z][\w-]*", text[max(0, m.start() - 40):m.start()].rsplit("\n", 1)[-1])
                if lead and lead[-1].lower() not in _QUALIFIERS and lead[-1].lower() not in _LEAD_WORDS \
                        and lead[-1].lower() not in ("of", "for", "in", "and", "with", "were", "was", "had"):
                    continue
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
    for extra in ("per", "systolic", "diastolic"):
        if fig.get(extra) is not None:
            entry[extra] = fig[extra]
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
# reporting period
# ---------------------------------------------------------------------------

_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")
_MONTH_YEAR = re.compile(
    r"\b(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?,?[ \t]+(?P<year>(?:19|20)\d{2})\b",
    re.IGNORECASE)
_RANGE_JOIN = re.compile(r"^\s*(?:-|–|—|to|through|thru|until|till)\s*$", re.IGNORECASE)
_QUARTER = re.compile(r"\b(?:Q(?P<q>[1-4])|(?P<word>first|second|third|fourth) quarter(?: of)?)[ \t]*"
                      r"(?:FY)?[ \t]*'?(?P<year>(?:19|20)\d{2})\b", re.IGNORECASE)
_YEAR_ENDED = re.compile(
    r"\b(?:(?P<year>(?:financial |fiscal )?year|twelve months|12 months)|(?P<half>half[- ]year|six months|6 months)|"
    r"(?P<nine>nine months|9 months)|(?P<quarter>quarter|three months|3 months))\s+(?:ended|ending)\s+",
    re.IGNORECASE)
_DAY_MARKERS = re.compile(
    r"\b(?:daily (?:report|revenue report|manager'?s? report|flash|summary)|night audit|business date|"
    r"for the day|day report|daily operations? report|end[- ]of[- ]day)\b", re.IGNORECASE)
_DAYS_LABELS = ("days in period", "days in the period", "number of days", "no. of days", "days in month",
                "reporting days", "operating days", "period days")


_MONTH_NAME = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
               r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
#: A range whose first end borrows the second's month or year: "between 1
#: January and 31 March 2026", "from 1 to 30 April 2026", "March 1 to
#: March 31, 2026".
_PARTIAL_RANGE = re.compile(
    rf"(?:\b(?:from|between|cover(?:s|ing)?|spanning|for)\s+(?:the\s+period\s+)?|(?=\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_NAME}\s)|"
    rf"(?={_MONTH_NAME}\s+\d))(?:"
    rf"(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?(?:\s+(?P<m1>{_MONTH_NAME}))?\s+(?:to|and|until|through|thru|till|-|–)\s+"
    rf"(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m2>{_MONTH_NAME}),?\s+(?P<y>(?:19|20)\d{{2}})\b"
    rf"|(?P<m1b>{_MONTH_NAME})\s+(?P<d1b>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:to|and|until|through|thru|till|-|–)\s+"
    rf"(?:(?P<m2b>{_MONTH_NAME})\s+)?(?P<d2b>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<yb>(?:19|20)\d{{2}})\b)",
    re.IGNORECASE)
#: A period stated as its length in days: "over the 31-day reporting
#: period", "during the 28 days of February".
_DAY_SPAN = re.compile(
    r"\b(?P<n>\d{1,4})[- ]day\s+(?:reporting\s+|review\s+|measurement\s+|operating\s+)?(?:period|window|month|cycle)\b"
    r"|\b(?:over|across|during|in|for|within|throughout)\s+(?:the|a|this|that)\s+(?:past\s+|last\s+|first\s+)?"
    r"(?P<n2>\d{1,4})\s+(?:calendar\s+|operating\s+|reporting\s+)?days\b(?!\s+(?:before|after|later|earlier|ago))",
    re.IGNORECASE)
_HALF_YEAR = re.compile(r"\b(?:H(?P<h>[12])|(?P<hw>first|second) half(?: of)?)[ \t]*(?:FY)?[ \t]*'?(?P<y>(?:19|20)\d{2})\b",
                        re.IGNORECASE)
#: A calendar year stated in prose: "during calendar year 2025",
#: "throughout 2025", "for the year 2025".
_CALENDAR_YEAR = re.compile(
    r"\b(?:calendar year|full year|(?:during|throughout|for|in|over)\s+(?:the\s+)?(?:calendar\s+|full\s+)?year|"
    r"during|throughout)\s+(?P<y>(?:19|20)\d{2})\b(?!\s*[-/–]\s*\d)", re.IGNORECASE)


def _month_number(name: str) -> int:
    low = name.lower().rstrip(".")[:3]
    return next(i for i, month in enumerate(_MONTHS, 1) if month.startswith(low))


def _days_in_month(year: int, month: int) -> int:
    from datetime import date as _date
    if month == 12:
        return 31
    return (_date(year, month + 1, 1) - _date(year, month, 1)).days


def _dates_with_positions(text: str) -> List[Tuple[str, int, int]]:
    out = []
    pos = 0
    while pos < len(text):
        hit = parse_date(text[pos:])
        if not hit:
            break
        out.append((hit[0], pos + hit[1], pos + hit[2]))
        pos += hit[2]
    return out


def reporting_period(text: str, figures: Optional[Sequence[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    """The period a report's figures cover, as the document states it.

    Read, in order: a stated number of days ("Days in period: 30"); a date
    range ("1 April 2026 to 30 April 2026", "2026-01-01 - 2026-03-31"); a
    month ("for the month of April 2026", "MONTHLY REPORT - OCTOBER 2026");
    a quarter ("Q1 2026"); a year ("year ended 31 December 2025"); a single
    day (a daily report, a night audit, a business date). ``days`` counts the
    calendar days the period spans, both ends included. None when the
    document states no period: a per-period metric is then not computed."""
    if not text:
        return None
    if figures is None:
        figures = extract_figures(text)
    if figures:
        fig = find_metric(figures, _DAYS_LABELS, "count")
        if fig is not None and isinstance(fig["value"], (int, float)) and 0 < fig["value"] <= 3660:
            return {"days": int(fig["value"]), "basis": "stated", "raw": fig.get("raw")}
    dates = _dates_with_positions(text)
    for (d1, s1, e1), (d2, s2, e2) in zip(dates, dates[1:]):
        join = text[e1:s2]
        between = re.search(r"\bbetween\s+$", text[max(0, s1 - 12):s1], re.IGNORECASE)
        if not (_RANGE_JOIN.match(join) or between and re.fullmatch(r"\s+and\s+", join)) or "\n" in join:
            continue
        a = datetime.strptime(d1, "%Y-%m-%d").date()
        b = datetime.strptime(d2, "%Y-%m-%d").date()
        if b >= a:
            return {"days": (b - a).days + 1, "basis": "range", "start": d1, "end": d2,
                    "raw": text[s1:e2]}
    partial = _PARTIAL_RANGE.search(text)
    if partial:
        g = {k.rstrip("b"): v for k, v in partial.groupdict().items() if v and k.endswith("b")} \
            or partial.groupdict()
        year = int(g["y"])
        m1 = _month_number(g["m1"]) if g.get("m1") else None
        m2 = _month_number(g["m2"]) if g.get("m2") else m1
        m1 = m1 or m2
        try:
            a = datetime(year, m1, int(g["d1"])).date()
            b = datetime(year, m2, int(g["d2"])).date()
        except ValueError:
            a = b = None
        if a and b and b >= a:
            return {"days": (b - a).days + 1, "basis": "range", "start": a.isoformat(), "end": b.isoformat(),
                    "raw": partial.group(0)}
    span = _DAY_SPAN.search(text)
    if span:
        days = int(span.group("n") or span.group("n2"))
        if 0 < days <= 3660:
            return {"days": days, "basis": "stated", "raw": span.group(0)}
    lines = text.splitlines()
    first = next((i for i, line in enumerate(lines) if line.strip()), 0)
    # each sentence of a line on its own: a paragraph that states the month
    # and, elsewhere, compares with last year is still a monthly report
    units = [(idx, sentence) for idx, line in enumerate(lines) for sentence in (split_sentences(line) or [line])]
    for idx, line in units:
        low = line.lower()
        monthly = re.search(r"\bmonth(?:ly)?\b|\bperiod\b|\bmtd\b|\breporting\b|\bsummary\b|\bstatement\b", low) or (
            idx - first < 2 and "report" in low) or re.search(
            r"\b(?<!as )(?:for|during|in|of|over|across|throughout)\s+(?:the month of\s+)?" + _MONTH_YEAR.pattern,
            line, re.IGNORECASE)
        if not monthly or re.search(r"\b(?:year|quarter|half)[- ](?:ended|ending|to date)\b|\bytd\b|"
                                    r"\b(?:full|financial|fiscal|calendar) year\b|\bq[1-4]\b", low) \
                and "month" not in low:
            continue
        m = _MONTH_YEAR.search(line)
        if m and not _starts_date(line, max(0, m.start() - 3)) and not re.search(r"\d\s*$", line[:m.start()]):
            month = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(m.group("month").lower()[:3]))
            year = int(m.group("year"))
            return {"days": _days_in_month(year, month), "basis": "month",
                    "start": f"{year:04d}-{month:02d}-01", "raw": m.group(0)}
    q = _QUARTER.search(text)
    if q:
        quarter = int(q.group("q")) if q.group("q") else ("first", "second", "third", "fourth").index(
            q.group("word").lower()) + 1
        year = int(q.group("year"))
        days = sum(_days_in_month(year, mo) for mo in range(3 * quarter - 2, 3 * quarter + 1))
        return {"days": days, "basis": "quarter", "raw": q.group(0)}
    y = _YEAR_ENDED.search(text)
    if y:
        end = parse_date(text[y.end():y.end() + 30])
        if end and end[1] == 0:
            b = datetime.strptime(end[0], "%Y-%m-%d").date()
            months = 12 if y.group("year") else 6 if y.group("half") else 9 if y.group("nine") else 3
            # the period is the months ending on that date: (end - n months, end]
            month_index = b.year * 12 + b.month - 1 - months
            year, month = divmod(month_index, 12)
            month += 1
            last = _days_in_month(year, month)
            if b.day == _days_in_month(b.year, b.month):
                a = datetime(year, month, last).date()  # month-end to month-end
            else:
                a = datetime(year, month, min(b.day, last)).date()
            return {"days": (b - a).days, "basis": "year" if months == 12 else "quarter" if months == 3 else
                    f"{months}_months", "end": end[0], "raw": text[y.start():y.end() + end[2]]}
    h = _HALF_YEAR.search(text)
    if h:
        half = int(h.group("h")) if h.group("h") else (1 if h.group("hw").lower() == "first" else 2)
        year = int(h.group("y"))
        days = sum(_days_in_month(year, mo) for mo in range(6 * half - 5, 6 * half + 1))
        return {"days": days, "basis": "half_year", "raw": h.group(0)}
    cy = _CALENDAR_YEAR.search(text)
    if cy:
        year = int(cy.group("y"))
        days = 366 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 365
        return {"days": days, "basis": "year", "raw": cy.group(0)}
    d = _DAY_MARKERS.search(text)
    if d:
        return {"days": 1, "basis": "day", "raw": d.group(0)}
    return None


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


#: Nouns that name a reference when a code follows them directly in running
#: text: "lot CX-24-0581 was compressed", "a deviation (DEV-2024-0112) was
#: raised", "Work Order WO-88213: replaced ...", "licence AME-55120".
_ID_NOUNS = (
    r"batch|sub-?lot|lot|work order|job card|task card|deviation|capa|change control|complaint|"
    r"non-?conformance|ncr|purchase order|sales order|invoice|credit note|ticket|incident|claim|policy|"
    r"licen[cs]e|permit|certificate|registration|serial|protocol|study|contract|shipment|consignment|"
    r"container|waybill|air waybill|bill of lading|booking|reservation|confirmation|folio|voucher|"
    r"requisition|docket|engineering order|service bulletin|accession|specimen|sample|tracking"
)
_ID_KEY_ALIASES = {"sublot": "lot", "sub lot": "lot", "license": "licence",
                   "non conformance": "nonconformance", "ncr": "nonconformance"}
_PROSE_ID = re.compile(
    rf"(?<![\w-])(?P<noun>(?i:{_ID_NOUNS}))"
    r"(?:\s+(?i:no\.?|number|#|id|code|ref\.?|reference|used|issued|raised|opened|logged))?"
    r"\s*(?:[:#]\s*|\(\s*)?"
    r"(?P<value>(?=[A-Z0-9\-/._]*\d)[A-Z0-9](?:[A-Z0-9]|[-/._](?=[A-Z0-9])){2,38})(?![\w-])"
    r"(?P<after>[ \t]*[%A-Za-z]*)"
)
#: Tax and company registrations, written in digit groups ("ABN 51 824 753 556").
_REGISTRATION_ID = re.compile(
    r"\b(?P<noun>ABN|ACN|ARBN|NZBN|UEN|EIN|TIN|CRN|GSTIN|GST(?:\s*(?:Reg(?:istration)?\.?\s*)?(?:No\.?|Number))?|"
    r"VAT(?:\s*(?:Reg(?:istration)?\.?\s*)?(?:No\.?|Number))?|(?i:tax id|company (?:registration )?(?:no\.?|number)))"
    r"\s*[:#]?\s*(?P<value>[A-Z]{0,2}\d{2,4}(?:[ -]?\d{2,4}){1,4})(?![\d])"
)
_REGISTRATION_KEYS = {"gst": "gst_number", "vat": "vat_number", "tax id": "tax_id",
                      "company registration": "company_number", "company": "company_number"}


def _prose_id_ok(value: str, after: str) -> bool:
    """A code read after an identifier noun is a reference, not a quantity,
    a year span or a date."""
    if not _looks_like_id(value) or re.fullmatch(r"\d+(?:\.\d+)?", value) and len(value) < 5:
        return False
    if re.fullmatch(r"\d+\.\d+", value):
        return False
    if re.fullmatch(r"(?:19|20)\d{2}[-/](?:\d{2}|(?:19|20)\d{2})", value):
        return False  # a fiscal year span
    word = after.strip().lower()
    if word.startswith("%") or word in UNIT_WORDS or word.rstrip("s") in UNIT_WORDS:
        return False  # "batch 250000 tablets"
    return True


def _registration_key(noun: str) -> str:
    low = re.sub(r"\s+", " ", noun.lower()).strip()
    low = re.sub(r"\s*(?:reg(?:istration)?\.?\s*)?(?:no\.?|number)$", "", low).strip()
    return _REGISTRATION_KEYS.get(low, low.replace(" ", "_"))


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
    for m in _REGISTRATION_ID.finditer(text):
        add(_registration_key(m.group("noun")), m.group("value"), generic=True)
    for m in _PROSE_ID.finditer(text):
        value = m.group("value")
        if _prose_id_ok(value, m.group("after")):
            noun = re.sub(r"[\s-]+", " ", m.group("noun").lower())
            add(_id_key(_ID_KEY_ALIASES.get(noun, noun)), value, generic=True)
    for label, value in text_pairs(text):
        if _ID_LABEL_LINE.match(label):
            token = value.split()[0] if value.split() else ""
            token = token.strip(".,;")
            if token and _looks_like_id(token):
                add(_id_key(re.sub(r"\s*(?:No\.?|Number|Num\.?|#|ID|Ref(?:erence)?|Code)\.?$",
                                   "", label, flags=re.IGNORECASE)), token, generic=True)
    return found


def extend_code_family(text: str, codes: Sequence[str]) -> List[str]:
    """Codes of the same family the document also cites in running text.

    A family is learnt from the codes already read (a transcript's table
    gives "CS 301" and "MATH 240", so the subject prefixes CS and MATH and
    their number lengths are known); every other occurrence of those
    prefixes with a number of that length is a code of the family too
    ("completed CS 499 (Senior Capstone)")."""
    shapes: Dict[str, set] = {}
    for code in codes:
        m = re.fullmatch(r"([A-Z]{2,6})([ -]?)(\d{2,5})([A-Z]?)", str(code).strip())
        if m:
            shapes.setdefault(m.group(1), set()).add(len(m.group(3)))
    if not shapes:
        return list(codes)
    out = list(codes)
    prefixes = "|".join(sorted(map(re.escape, shapes), key=len, reverse=True))
    for m in re.finditer(rf"(?<![\w-])({prefixes})([ -]?)(\d{{2,5}})([A-Z]?)(?![\w-]|[.,]\d)", text or ""):
        if len(m.group(3)) not in shapes[m.group(1)]:
            continue
        code = m.group(0)
        normalized = {re.sub(r"[ -]", "", c) for c in out}
        if re.sub(r"[ -]", "", code) not in normalized:
            out.append(code)
    return out


_ID_HEADER = re.compile(
    r"(?i)^(?:(?P<acronym>sku|upc|ean|gtin|ndc|isin|cusip|mrn|npi|msn|esn|p/n|s/n|asin|imei|vin)|"
    r"(?P<named>[a-z][a-z /&.'-]{0,30}?)\s*(?:no\.?|number|num\.?|#|id|code|ref(?:erence)?)|"
    r"(?P<noun>batch|lot|course|module|registration|tail|serial|part|work order|invoice|order|ticket|policy|"
    r"claim|account|flight|certificate|licen[cs]e|permit|container|shipment|booking|reservation))$")
#: A code cell may hold one space between its letters and digits ("CS 301").
_SPACED_CODE = re.compile(r"[A-Z]{1,6} \d{2,5}[A-Z]?")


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
            cell = cell.strip()
            if not m or not _looks_like_id(cell) or " " in cell and not _SPACED_CODE.fullmatch(cell):
                continue
            if m.group("acronym"):
                key = m.group("acronym").lower().replace("/", "")
                key = {"pn": "part_number", "sn": "serial_number"}.get(key, key)
            elif m.group("noun"):
                if not re.search(r"[A-Za-z]", cell) and len(re.sub(r"\D", "", cell)) < 4:
                    continue  # a short count under a noun header is not a code
                noun = m.group("noun").lower()
                key = "course_code" if noun in ("course", "module") else _id_key(_ID_KEY_ALIASES.get(noun, noun))
            else:
                key = _id_key(m.group("named"))
            out.append((key, cell))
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


def n_number_ok(code: str) -> bool:
    """A US civil aircraft mark: N, then up to five characters -- one to five
    digits (the first not 0) and at most two trailing letters (no I or O)."""
    m = re.fullmatch(r"N([1-9]\d{0,4})([A-HJ-NP-Z]{0,2})", code or "")
    return bool(m) and len(m.group(1)) + len(m.group(2)) <= 5 and len(code) >= 4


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

#: Words that open the next field of a form, not a name: "Room", "Arrival",
#: "Date", "Tel" ... in "Guest: Ana Duarte Room 412", "Captain: J. Moreau Date: ...".
LABEL_WORDS = frozenset({
    "date", "dated", "room", "rm", "suite", "tel", "telephone", "phone", "mobile", "email", "e-mail", "fax",
    "address", "ref", "reference", "no", "number", "id", "arrival", "departure", "check-in", "check-out",
    "checkin", "checkout", "nights", "rate", "time", "signature", "signed", "title", "position", "dept",
    "department", "station", "base", "licence", "license", "period", "total", "amount", "status", "type",
    "dob", "mrn", "age", "sex", "gender", "account", "acct", "flight", "aircraft", "reg", "registration",
    "page", "folio", "confirmation", "reservation", "booking", "invoice", "company", "membership",
    "member", "loyalty", "guests", "adults", "children", "nationality", "passport", "ward", "bed", "unit",
    "location", "seat", "class", "fare", "pnr", "ticket", "gate", "remarks", "notes", "comments",
})
#: Lower-case words that belong inside a name: "Maria de la Cruz", "Ludwig van Beethoven".
NAME_PARTICLES = frozenset({"de", "del", "della", "der", "den", "da", "das", "do", "dos", "di", "du", "la",
                            "le", "van", "von", "bin", "binti", "bint", "ibn", "al", "el", "y", "ter", "ten",
                            "st", "mc", "mac"})
_NAME_TOKEN = re.compile(r"[A-Z][A-Za-z'’\-]*\.?|[a-z]+(?![A-Za-z'’\-])")


def read_name(text: str, start: int, max_words: int = 5, extra_stops: Iterable[str] = ()) -> str:
    """The person's name that starts at ``start``: capitalised words (and
    initials, and particles such as "de", "van") on the same line, up to the
    first thing that is not part of a name -- a comma, a bracket, a digit,
    an ordinary lower-case word, two spaces or a tab, a word that opens the
    next field ("Room", "Date", a word followed by ":"), or a role word
    (``extra_stops``)."""
    stops = {s.lower() for s in extra_stops}
    words: List[str] = []
    pos = start
    line_end = text.find("\n", start)
    line_end = len(text) if line_end == -1 else line_end
    while pos < line_end and len(words) < max_words:
        gap = re.match(r"[ \t]*", text[pos:line_end]).group(0)
        if words and (not gap or "\t" in gap or len(gap) > 1):
            break
        pos += len(gap)
        m = _NAME_TOKEN.match(text, pos, line_end)
        if not m:
            break
        word = m.group(0)
        bare = word.rstrip(".").lower()
        after = text[m.end():m.end() + 3]
        if word[0].islower() and (bare not in NAME_PARTICLES or not words):
            break
        if re.match(r"[ \t]*[:=]", after) or bare in LABEL_WORDS and words:
            break
        if stops and words:
            rest = text[pos:line_end].lower()
            if any(rest.startswith(s) and not rest[len(s):len(s) + 1].isalpha() for s in stops):
                break
        words.append(word)
        pos = m.end()
    while words and words[-1].rstrip(".").lower() in NAME_PARTICLES | LABEL_WORDS:
        words.pop()
    return " ".join(words).strip()


_ORG_WORD = re.compile(r"[A-Z0-9][A-Za-z0-9'’.\-]*|&|(?:and|of|the|de|du|la|le|for|on|at|by)(?![A-Za-z])")
_ORG_LINKS = ("&", "and", "of", "the", "de", "du", "la", "le", "for", "on", "at", "by")


def read_organisation(text: str, start: int, max_words: int = 8) -> str:
    """The organisation named at ``start``: a name with its legal or
    institutional form ("Skylane Regional Airlines Ltd" in "Skylane Regional
    Airlines Ltd operates ..."), or else its capitalised words on that line,
    up to the first ordinary word, comma, bracket or next field."""
    line_end = text.find("\n", start)
    line = text[start:len(text) if line_end == -1 else line_end]
    org = _ORG.match(line)
    if org:
        return _clean_name(org.group("name"))
    words: List[str] = []
    pos = 0
    while pos < len(line) and len(words) < max_words:
        gap = re.match(r"[ \t]*", line[pos:]).group(0)
        if words and (not gap or "\t" in gap or len(gap) > 1):
            break
        pos += len(gap)
        m = _ORG_WORD.match(line, pos)
        if not m or (not words and not m.group(0)[:1].isupper()):
            break
        if re.match(r"[ \t]*[:=]", line[m.end():]) or (words and m.group(0).lower() in LABEL_WORDS):
            break
        words.append(m.group(0))
        pos = m.end()
    while words and (words[-1].lower() in _ORG_LINKS or words[-1].lower() in LABEL_WORDS):
        words.pop()
    return " ".join(words).rstrip(".,")


def trim_label_tail(name: str, following: str, role_words: Iterable[str] = ()) -> str:
    """A name read up to the next field's label loses that label: "Lena
    Moritz First Officer" before ": Raj Patel" is "Lena Moritz"."""
    if not re.match(r"\s*[:=]", following or ""):
        return name
    words = name.split()
    low = [w.lower().strip(".,") for w in words]
    roles = {r.lower() for r in role_words}
    for k in range(min(4, len(words) - 1), 0, -1):
        tail = " ".join(low[-k:])
        if tail in roles or all(w in LABEL_WORDS for w in low[-k:]):
            return " ".join(words[:-k])
    return " ".join(words[:-1]) if len(words) > 1 else ""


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
            if org:
                name = org.group("name")
            else:
                # the value runs up to the next field: "Lena Moritz First
                # Officer: Raj Patel" names one person, then the next label
                head, colon, _ = value.partition(":")
                name = re.split(r",|;|\s{2,}|\t|\s+\(", head)[0]
                if colon:
                    name = trim_label_tail(name, ":", role_words)
                if _PERSON.match(_clean_name(name)) or re.match(r"(?:Mr|Mrs|Ms|Miss|Dr|Prof)\b", name):
                    name = read_name(name, 0, max_words=8, extra_stops=role_words) or name
            add(name, low, "labelled")
    role_phrase = re.compile(
        rf"\b(?P<role>{role_re})(?P<sep>[ \t]*[:\-–]?[ \t]+)(?P<name>[A-Z](?:[^\s,;:()]|[ ](?=\S)){{2,80}})",
        re.IGNORECASE)
    pos = 0
    while True:
        m = role_phrase.search(text, pos)
        if not m:
            break
        pos = m.end()
        if m.group("role").lower() in ("from", "to", "party"):
            continue
        name = m.group("name")
        org = _ORG.match(name)
        if org:
            add(org.group("name"), m.group("role"), "role_phrase")
            pos = m.start("name") + org.end()
            continue
        if not re.search(r"[:\-–]", m.group("sep")) and name.isupper():
            continue  # a title in capitals ("CAMO SURVEILLANCE AUDIT REPORT"), not a name
        trimmed = trim_label_tail(name, text[m.end("name"):], role_words)
        if trimmed != name:
            # the next field's label ends the name; read that field next
            pos = m.start("name") + len(trimmed)
            name = trimmed
        if name and _PERSON.match(_clean_name(name)):
            add(name, m.group("role"), "role_phrase")
    for m in _ADDRESSED.finditer(text):
        org = _ORG.match(text, m.start("name"))
        name = org.group("name") if org and org.end() >= m.end("name") else m.group("name")
        add(name, m.group("role").lower(), "addressed")
    for m in _CAPTION.finditer(text):
        add(m.group("a"), None, "caption")
        add(m.group("b"), None, "caption")
    name_then_role = re.compile(
        rf"^\s*(?P<name>[A-Z][^,\n]{{2,60}}),\s+(?:[A-Za-z.&]+,?\s+){{0,5}}(?P<role>{role_re})\s*$",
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


#: Labels under which documents state their conclusion, as a "Label: ..."
#: line or as a heading over the paragraph that states it.
_CONCLUSION_LABEL = (
    r"(?:(?:overall|final|general|summary|audit|inspection|assessment|review|test|qc|qa|release|batch|"
    r"examiner'?s?|auditor'?s?|inspector'?s?|reviewer'?s?|committee'?s?|panel'?s?|board'?s?)\s+)?"
    r"(?:conclusions?|outcome|result|decision|verdict|disposition|determination|opinion|"
    r"recommendations?|assessment|impression|findings?|rating|judg(?:e)?ment|ruling|status)"
)
_CONCLUSION_LINE = re.compile(rf"^\s*(?:[-*•]\s*)?(?P<label>{_CONCLUSION_LABEL})\s*[:=\-–]\s*(?P<value>\S.*)$",
                              re.IGNORECASE)
_CONCLUSION_HEADING = re.compile(rf"^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?P<label>{_CONCLUSION_LABEL})\s*:?\s*$",
                                 re.IGNORECASE)
#: Labels that only name a conclusion when they head or open one (a test
#: table's "Result: 99.4%" is a reading, not the document's conclusion).
_WEAK_LABELS = re.compile(r"^(?:test\s+)?(?:result|status|rating|findings?)$", re.IGNORECASE)
#: A sentence that states the writer's conclusion in running text.
_CONCLUSION_CUE = re.compile(
    r"\bin (?:our|my|the (?:committee|panel|board|inspector|auditor|assessor)'?s?) opinion\b|"
    r"\b(?:we|i|the (?:committee|panel|board|commission|auditors?|inspectors?|assessors?|reviewers?|court|"
    r"tribunal|examiner))\s+(?:therefore\s+|accordingly\s+)?"
    r"(?:conclude[sd]?|determine[sd]?|decide[sd]?|recommend(?:s|ed)?|find|found|rule[sd]?|hold|held)\b|"
    r"\b(?:it (?:was|is|has been) |was |is )(?:concluded|determined|decided|recommended)\b|"
    r"\b(?:concluded|determined) that\b|\bin conclusion\b|\boverall,",
    re.IGNORECASE)
#: How a stated conclusion reads when the domain's own wording does not name
#: it: unfavourable, conditional or favourable. The negative wording is
#: tried first, so "not approved" is not read as "approved".
_POLARITY = (
    ("unfavourable", "Unfavourable outcome", re.compile(
        r"\b(?:fail(?:s|ed|ure)?|reject(?:s|ed|ion)?|not (?:be |been )?(?:met|approved?|accept(?:ed)?|"
        r"released?|compliant|satisfactory|acceptable|recommended|recommend|granted?|airworthy|in compliance|"
        r"enforceable|valid|eligible|fit for (?:purpose|use))|non-?complian(?:t|ce)|unenforceable|invalid|void|"
        r"non-?conform(?:ing|ance|ity)|do(?:es)? not (?:comply|conform|meet|pass|satisfy)|out of specification|"
        r"\bOOS\b|unsatisfactory|unacceptable|denied|refused|declined|withdrawn|revoked|suspended|terminated|"
        r"grounded|unserviceable|unairworthy|adverse|disclaim(?:s|ed|er)?|deficien(?:t|cy|cies)|ineligible|"
        r"quarantined?|recalled?|destroyed|scrapped)\b", re.IGNORECASE)),
    ("conditional", "Conditional outcome", re.compile(
        r"\b(?:conditional(?:ly)?|subject to|with (?:the following )?conditions|provisional(?:ly)?|pending|"
        r"qualified|deferred|on hold|under review|partial(?:ly)?|with (?:minor )?(?:observations|exceptions|"
        r"reservations)|warning|probation|monitoring)\b", re.IGNORECASE)),
    ("favourable", "Favourable outcome", re.compile(
        r"\b(?:pass(?:es|ed)?|approved?|accept(?:ed|able)|released?|compl(?:ies|y|iant|ied)|conform(?:s|ing)?|"
        r"satisfactory|meets|met|granted|serviceable|airworthy|stable|recommended|unmodified|unqualified|"
        r"enforceable|valid|fit for (?:purpose|use)|"
        r"(?:in )?good standing|confirmed|cleared|eligible|successful(?:ly)?|no (?:significant |material )?"
        r"(?:findings|issues|exceptions|deficiencies|concerns|non-?conformities|discrepancies))\b",
        re.IGNORECASE)),
)


def _conclusion_candidates(text: str) -> List[Tuple[str, str]]:
    """(label, sentence) pairs the document gives as its conclusion: the value
    of a "Conclusion: ..." line, or the sentences of the paragraph under a
    conclusion heading."""
    out: List[Tuple[str, str]] = []
    lines = (text or "").splitlines()
    for idx, line in enumerate(lines):
        m = _CONCLUSION_LINE.match(line)
        if m and not (_WEAK_LABELS.match(m.group("label").strip())
                      and not _POLARITY_ANY.search(m.group("value"))):
            value = m.group("value").strip()
            if not re.fullmatch(r"[-−(]?[$€£¥₹]?\d[\d,.]*\)?\s*%?\s*\w{0,6}", value):
                out.append((m.group("label").strip(), value))
            continue
        h = _CONCLUSION_HEADING.match(line)
        if not h or len(line.split()) > 6:
            continue
        body: List[str] = []
        for following in lines[idx + 1:]:
            if not following.strip():
                if body:
                    break
                continue
            if _CONCLUSION_HEADING.match(following) or (
                    len(following.split()) <= 6 and not re.search(r"[.!?:;]\s*$", following.strip())
                    and following.strip()[:1].isupper() and body):
                break
            body.append(following.strip())
        for sentence in split_sentences(" ".join(body)):
            out.append((h.group("label").strip(), sentence))
    return out


_POLARITY_ANY = re.compile("|".join(p.pattern for _, _, p in _POLARITY), re.IGNORECASE)


def _statement(hits: Sequence[str]) -> str:
    return next((s for s in hits if len(s.split()) >= 6 and not s.isupper()),
                next((s for s in hits if len(s.split()) >= 6), hits[0]))


#: Headings that open a new part of a report (an auditor's report, an
#: inspection or audit report): a section under one heading ends at the next.
_REPORT_HEADING = re.compile(
    r"(?i)^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?:(?:basis for|qualified|adverse|unmodified|unqualified|disclaimer of)\b.*opinion|"
    r"opinions?|(?:key|critical) audit matters?|emphasis of (?:a )?matters?|other matters?(?:\s*[-–—:]\s*\S.*)?|"
    r"other information|"
    r"material uncertainty.*going concern|going concern|responsibilities? .*|auditor'?s'? responsibilit.*|"
    r"report on .*|internal control over financial reporting|restatement.*|summary|scope|"
    r"(?:audit |inspection )?(?:findings|observations|conclusions?|recommendations?)|non-?conformit(?:y|ies)|"
    r"deficiencies|exceptions|corrective actions?|management(?:'s)? response|sign(?:ed|ature)s?|"
    r"distribution|attendees|introduction|background|methodology)\s*:?\s*$")


def _is_heading(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and len(stripped.split()) <= 10 and not re.search(r"[.!?;,]\s*$", stripped) \
        and stripped[:1].isupper() and not re.match(r"^\s*(?:[-*•]|\d+[.)])\s", line)


def _section_items(lines: Sequence[str], idx: int) -> List[Tuple[Optional[str], str]]:
    """The items of the section under the heading at ``idx``: each a
    (sub-heading, paragraph) pair. "Critical Audit Matters" followed by
    "Revenue recognition ..." / its paragraph / "Impairment of goodwill ..." /
    its paragraph gives two items; a single paragraph gives one item with no
    sub-heading. The section ends at the next report heading."""
    items: List[Tuple[Optional[str], str]] = []
    title: Optional[str] = None
    para: List[str] = []

    def close() -> None:
        nonlocal title, para
        if para:
            items.append((title, " ".join(para)))
        elif title:
            items.append((None, title))
        title, para = None, []

    listed = False  # the section is a numbered / bulleted list
    gap = False
    for line in lines[idx + 1:]:
        stripped = line.strip()
        if not stripped:
            if para:
                close()
            gap = True
            continue
        if _REPORT_HEADING.match(stripped) and (items or para or title):
            break
        if stripped.startswith("/s/"):
            break
        item = _LIST_ITEM.match(line)
        if item:
            # each listed item is its own passage, without its marker
            close()
            listed, gap = True, False
            para.append(item.group("desc").strip())
            continue
        if listed and gap and not line[:1].isspace():
            break  # a list ends at the first unindented line after a gap
        gap = False
        if _is_heading(stripped) and not para:
            if title:
                close()
            title = stripped.rstrip(":")
            continue
        if _is_heading(stripped) and para and len(stripped.split()) <= 8:
            close()
            title = stripped.rstrip(":")
            continue
        para.append(stripped)
    close()
    return items


def _subject(passage: str) -> Optional[str]:
    sm = re.search(r"\b(?:which|that)\s+(?:describes?|indicates?|explains?|sets out|discloses?|refers to)\s+"
                   r"(?:that\s+)?(?P<subject>(?:[^.;]|\.(?=\d)){8,240})", passage, re.IGNORECASE) or re.search(
        r"\b(?:relat(?:ed|ing) to|in respect of|regarding|concerning)\s+(?P<subject>(?:[^.;,]|[.,](?=\d)){8,200})",
        passage, re.IGNORECASE)
    return sm.group("subject").strip() if sm else None


def _flag_passages(text: str, name: str, fx: str) -> List[Dict[str, Any]]:
    """Every passage that raises one flagged condition: for a heading ("Key
    Audit Matters"), one entry per item of the section under it; otherwise
    each sentence that raises it."""
    lines = (text or "").splitlines()
    out: List[Dict[str, Any]] = []
    seen = set()
    # A condition the report gives a section of its own is that section's
    # matter; a sentence elsewhere that names the heading ("... described in
    # the Basis for Qualified Opinion paragraph") only refers to it.
    has_section = any(_is_heading(line) and re.search(fx, line, re.IGNORECASE) for line in lines)
    for idx, line in enumerate(lines):
        if not re.search(fx, line, re.IGNORECASE):
            continue
        if has_section and not _is_heading(line):
            continue
        if _is_heading(line):
            heading = line.strip().rstrip(":")
            for title, paragraph in _section_items(lines, idx):
                sentences = split_sentences(paragraph)
                if not sentences:
                    continue
                entry: Dict[str, Any] = {"flag": name, "heading": heading, "statement": sentences[0][:400]}
                if title:
                    entry["title"] = title
                subject = _subject(sentences[0]) or (title if title else None)
                if subject:
                    entry["subject"] = subject
                key = (name, entry["statement"])
                if key not in seen:
                    seen.add(key)
                    out.append(entry)
            continue
        for sentence in split_sentences(line):
            if not re.search(fx, sentence, re.IGNORECASE):
                continue
            entry = {"flag": name, "statement": sentence[:400]}
            subject = _subject(sentence)
            if subject:
                entry["subject"] = subject
            key = (name, entry["statement"])
            if key not in seen:
                seen.add(key)
                out.append(entry)
    return out


def _matters(text: str, flags: Sequence[Tuple[str, str]]) -> List[Dict[str, Any]]:
    """The passage behind each flagged condition: for a heading ("Emphasis of
    Matter"), the first sentence of the section under it (not its
    sub-heading run into it); otherwise the sentence that raises it.
    ``subject`` is what that passage says the matter is about ("... which
    describes the uncertainty related to ...")."""
    out: List[Dict[str, Any]] = []
    for name, fx in flags:
        passages = _flag_passages(text, name, fx)
        if passages:
            first = dict(passages[0])
            first.pop("title", None)
            if passages[0].get("title") and "subject" not in first:
                first["subject"] = passages[0]["title"]
            out.append(first)
    return out


# ---------------------------------------------------------------------------
# findings: what an audit, inspection or review report raises
# ---------------------------------------------------------------------------

_FINDING_KINDS = (r"(?:audit\s+)?finding|observation|non-?conformit(?:y|ies)|non-?conformance|nc|ncr|deficiency|"
                  r"exception|issue|corrective action request|car|recommendation|violation|citation")
_SEVERITY = (r"level\s*[1-3]|level\s+(?:one|two|three)|major|minor|critical|high|medium|moderate|low|"
             r"category\s*[a-d1-3]|cat\.?\s*[a-d1-3]|observation|significant|material|"
             r"priority\s*[1-4]|p[1-4]")
_FINDING_LINE = re.compile(
    rf"^\s*(?:[-*•]\s*)?(?P<kind>(?i:{_FINDING_KINDS}))(?![A-Za-z])\s*"
    r"(?:(?i:no\.?|number|#|ref\.?)\s*)?(?P<ref>(?=[A-Z0-9.\-/]*\d)[A-Z0-9][A-Z0-9.\-/]*)?\s*"
    rf"(?:[(\[](?P<level>(?i:{_SEVERITY})[^)\]]{{0,30}})[)\]])?\s*[:.\-–—]\s*(?P<desc>\S.*)$")
_LEVEL_LEAD = re.compile(rf"^\s*[(\[]?(?P<level>(?i:{_SEVERITY}))(?:\s+(?i:finding|non-?conformity))?[)\]]?\s*[:\-–—]\s+")
_FINDINGS_HEADING = re.compile(
    r"(?i)^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?:audit |inspection |survey |review |key )?"
    r"(?:findings|observations|non-?conformit(?:y|ies)|deficiencies|exceptions|issues identified|"
    r"findings and observations|findings and recommendations|violations|(?:critical|major|minor) violations)"
    r"\s*(?:raised|identified|noted|observed|cited|found)?\s*:?\s*$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*•▪◦]|\(?\d{1,2}[.)]|\(?[a-z][.)])\s+(?P<desc>\S.*)$")
_FIELD_LINE = re.compile(
    r"^\s*(?P<label>(?i:corrective action(?: due| required| plan)?|due(?: date)?|target date|deadline|"
    r"requirement|reference|regulation|standard|clause|root cause|status|owner|responsible|"
    r"action(?: required)?|recommendation|response|management response|evidence|risk|severity|level|"
    r"category|classification|location|area|closure date))\s*[:\-–]\s*(?P<value>\S.*)$")


def _severity(text: str) -> Optional[str]:
    m = re.search(rf"(?i)\b(?:{_SEVERITY})\b", text or "")
    if not m:
        return None
    level = re.sub(r"\s+", " ", m.group(0).lower()).replace("cat.", "category").replace("cat ", "category ")
    level = {"level one": "level 1", "level two": "level 2", "level three": "level 3"}.get(level, level)
    return re.sub(r"(level|category|priority)\s*", r"\1 ", level).strip()


def extract_findings(text: str, flags: Sequence[Tuple[str, str]] = ()) -> List[Dict[str, Any]]:
    """The findings a report raises, each as a structured entry.

    * labelled findings: "Finding 1 (Level 2): ...", "NCR-0042 - Major: ...",
      "Observation 3: ...", with the fields the next lines give
      ("Corrective action due: ...", "Root cause: ...", "Status: ...");
    * items listed under a findings heading ("Findings", "Non-conformities",
      "Deficiencies noted"), numbered or bulleted;
    * every passage that raises one of the block's flagged conditions (a
      going-concern uncertainty, a material weakness, each key audit matter,
      a basis for a modified opinion).

    Each finding: ``category`` (the kind of finding or the flag), ``statement``
    (the document's words), and where the document gives them ``reference``,
    ``level``, ``title``, ``heading``, ``subject`` and ``fields``."""
    if not text:
        return []
    lines = text.splitlines()
    out: List[Dict[str, Any]] = []
    seen = set()

    def add(entry: Dict[str, Any]) -> None:
        key = re.sub(r"\W+", " ", entry["statement"].lower()).strip()[:160]
        if not key or key in seen:
            return
        seen.add(key)
        out.append(entry)

    def fields_after(i: int) -> Tuple[Dict[str, str], int]:
        fields: Dict[str, str] = {}
        j = i + 1
        while j < len(lines) and lines[j].strip():
            fm = _FIELD_LINE.match(lines[j])
            if not fm or _FINDING_LINE.match(lines[j]):
                break
            fields[re.sub(r"\s+", "_", fm.group("label").lower())] = fm.group("value").strip()
            j += 1
        return fields, j

    idx = 0
    under_heading = False
    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            idx += 1
            continue
        if _FINDINGS_HEADING.match(line):
            under_heading = True
            idx += 1
            continue
        m = _FINDING_LINE.match(line)
        if m and not re.match(r"(?i)(?:issue|recommendation)s?\s*$", m.group("kind")) or (
                m and (m.group("ref") or m.group("level") or under_heading)):
            desc = m.group("desc").strip()
            level = m.group("level")
            lead = _LEVEL_LEAD.match(desc)
            if not level and lead:
                level = lead.group("level")
                desc = desc[lead.end():]
            kind = re.sub(r"\s+", " ", m.group("kind").lower())
            if kind in ("nc", "ncr", "non-conformance", "nonconformance", "non conformance") or \
                    kind.startswith("non"):
                kind = "non-conformity"
            entry: Dict[str, Any] = {"category": kind.replace("audit ", ""), "statement": desc[:400]}
            if m.group("ref"):
                entry["reference"] = m.group("ref").rstrip(".")
            severity = _severity(level) if level else None
            if severity:
                entry["level"] = severity
            elif kind == "observation":
                entry["level"] = "observation"
            fields, nxt = fields_after(idx)
            if fields:
                entry["fields"] = fields
                if "level" not in entry:
                    lvl = _severity(fields.get("level") or fields.get("severity") or fields.get("category") or "")
                    if lvl:
                        entry["level"] = lvl
            add(entry)
            idx = nxt
            continue
        if under_heading:
            item = _LIST_ITEM.match(line)
            if item:
                desc = item.group("desc").strip()
                entry = {"category": "finding", "statement": desc[:400]}
                lead = _LEVEL_LEAD.match(desc)
                level = _severity(lead.group("level")) if lead else None
                if lead:
                    entry["statement"] = desc[lead.end():][:400]
                if level:
                    entry["level"] = level
                fields, nxt = fields_after(idx)
                if fields:
                    entry["fields"] = fields
                add(entry)
                idx = nxt
                continue
            if _is_heading(line) and not _FIELD_LINE.match(line):
                under_heading = False
        idx += 1
    for name, fx in flags:
        for passage in _flag_passages(text, name, fx):
            if passage.get("heading") and _FINDINGS_HEADING.match(passage["heading"]):
                continue  # that section's items are findings already
            entry = {"category": name, "statement": passage["statement"]}
            for key in ("title", "heading", "subject"):
                if passage.get(key):
                    entry[key] = passage[key]
            add(entry)
    return out


def classify_conclusion(text: str, rules: Sequence[Dict[str, Any]],
                        flags: Sequence[Tuple[str, str]] = ()) -> Dict[str, Any]:
    """The conclusion a document states.

    Always an object, so the declared ``conclusion`` output is always there:
    ``stated`` says whether the document states one. The statement comes from
    the document's own conclusion (a "Conclusion:/Outcome:/Decision: ..."
    line, a paragraph under such a heading, or a sentence that concludes in
    running text) or from the domain's standard wording anywhere in it.
    ``rules`` are tried in order (the most specific/severe first, so a
    negated or qualified statement is not read as a clean one); each has a
    ``category``, a ``label`` and ``patterns`` (regexes). A stated conclusion
    no domain rule names is classified by its wording as favourable,
    conditional or unfavourable (or just "stated"). ``flags`` (name, regex)
    are the conditions the text also raises (a going-concern uncertainty, an
    emphasis of matter); ``matters`` gives the passage behind each."""
    raised = [name for name, fx in flags if re.search(fx, text or "", re.IGNORECASE)]
    findings = extract_findings(text, [(n, fx) for n, fx in flags if n in raised])
    for finding in findings:
        level = finding.get("level")
        if level and finding["category"] not in raised:
            # a labelled finding raises its own condition ("level 2 finding")
            name = re.sub(r"\W+", "_", level if level in ("observation", finding["category"])
                          else f"{level} {finding['category']}").strip("_")
            if name not in raised:
                raised.append(name)
    result: Dict[str, Any] = {"stated": False, "category": None, "label": None, "statement": None,
                              "source": None, "flags": raised,
                              "matters": _matters(text, [(n, fx) for n, fx in flags if n in raised]),
                              "findings": findings}
    if not text:
        return result

    def found(category: str, label: str, statement: str, source: str) -> Dict[str, Any]:
        result.update(stated=True, category=category, label=label, statement=statement[:400], source=source)
        return result

    candidates = _conclusion_candidates(text)
    # 1. the domain's wording in the document's own conclusion
    for rule in rules:
        hits = [s for _, s in candidates if any(re.search(p, s, re.IGNORECASE) for p in rule["patterns"])]
        if hits:
            return found(rule["category"], rule.get("label", rule["category"]), _statement(hits), "labelled")
    # 2. the domain's wording anywhere in the document
    sentences = split_sentences(text)
    for rule in rules:
        hits = [s for s in sentences if any(re.search(p, s, re.IGNORECASE) for p in rule["patterns"])]
        if hits:
            return found(rule["category"], rule.get("label", rule["category"]), _statement(hits), "text")
    # 3. a stated conclusion in other words: labelled first, then a sentence
    #    that concludes in running text
    concluding = [s for s in sentences if _CONCLUSION_CUE.search(s) and len(s.split()) >= 4]
    for source, pool in (("labelled", [s for _, s in candidates]), ("prose", concluding)):
        if not pool:
            continue
        for category, label, pattern in _POLARITY:
            hits = [s for s in pool if pattern.search(s)]
            if hits:
                return found(category, label, _statement(hits), source)
        return found("stated", "Conclusion stated", _statement(pool), source)
    return result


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
        "conclusion": classify_conclusion(text, conclusion_rules, conclusion_flags),
    }
