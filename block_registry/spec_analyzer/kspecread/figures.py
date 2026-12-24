"""Every figure of one sentence: its number, unit or currency, and what it is written together with.

A number is given only where it can be read in one way. Its multiplier is taken in where it stands beside it ("2.5 million",
"SAR 45M"); one that stands at the other end of a range ("USD 4-5 million") is not, and the figure is listed as not read with
the numbers it may be. Two figures of a range are two figures, each with the range they are the ends of. Nothing is added up
or multiplied. What holds a digit and is no figure (a clause's number, "A-101") is listed as a reference or a code, so no
digit of a text goes missing. Standard library only.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from .codes import Places, dates_in, grades_in, standards_in
from .numbers import (
    ANY_WORD, SHORT_TIMES, TIMES_WORD, WORD_TIMES, Hand, amount, grouped_by_points, in_parts, short_times, times_behind, too_large, worded,
)
from .units import END_OR_STROKE, GAP, ONE_UNIT, UNIT, base_unit, number, unit_of

_FLAGS = re.IGNORECASE
_FIGURE = re.compile(r"\d+(?:[.,'\u2019\u066b\u066c]\d+|/\d+|\^\d+)*(?:[\u00a0\u202f]\d{3}(?!\d))*(?:[.,]\d+)?|(?<![\w.])\.\d+")
#: "1 250": a gap between the thousands of one figure, or two figures.
_GAPPED = re.compile(r"(?: \d{3}(?!\d))+(?:[.,]\d{1,2}(?!\d))?")

# ── Currencies ───────────────────────────────────────────────────────────────
_CODES = ("AED AFN AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD "
          "EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP "
          "LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR "
          "SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SYP SZL THB TJS TMT TND TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWL").split()
#: Words of their own in a line of capitals, and currencies elsewhere.
_WORDS_TOO = ("TRY", "CUP", "MOP", "PEN", "CAD", "SOS", "GEL", "COP", "LAK", "BAM")
_COIN_WORD = r"(?:riyals?|rials?|dirhams?|dollars?|euros?|dinars?|rupees?|francs?|yen|yuan|renminbi|pounds?\s+sterling|sterling)"
_COIN = rf"(?:(?:US|A|C|HK|S|NZ)\$|[$\u20ac\u00a3\u00a5\u20b9\u20bd\u20ba\u20a9\ufdfc]|(?<![A-Za-z])(?:{'|'.join(_CODES)}|Rs|SR|Dhs?|QR|KD|BD|RO)\.?)"
_COIN_BEFORE = re.compile(rf"(?P<c>{_COIN}|(?<![A-Za-z])(?i:{_COIN_WORD}))(?:\s*(?:/|(?i:per)\s)\s*(?P<per>(?i:{ONE_UNIT})))?[\s(:=]{{0,4}}$")
_COIN_AFTER = re.compile(rf"\s{{0,3}}(?P<c>(?:(?:US|U\.S\.|UAE|[A-Z][a-z]{{2,10}})\s+)?(?i:{_COIN_WORD})(?![A-Za-z])|{_COIN}(?![A-Za-z]))(?P<next>\s{{0,3}}\d)?")
#: "US dollars", "Saudi riyals": what stands before the word of a currency.
_WHOSE = re.compile(r"(?:(?:US|U\.S\.|UAE|[A-Z][a-z]{2,10})\s+)?")
#: "bag", "m2" and "s2" can stand under a stroke; "T16" and "DN100" are codes.
_CAN_BE_UNDER = re.compile(r"(?:[^\W\d]|[%\-])+|[A-Za-z]{1,3}[23\u00b2\u00b3]")
_PER = re.compile(rf"\s{{0,3}}(?:/\s?|(?:per|a|each)\s+)(?P<u>(?:(?:square|cubic|linear|running|calendar|working)\s+)?[A-Za-z][\w\u00b2\u00b3%\-]*)", _FLAGS)

# ── Units ────────────────────────────────────────────────────────────────────
_UNIT_AFTER = re.compile(rf"(?P<tie>{GAP}{{0,6}}|-|{GAP}{{0,6}}[\r\n\f]\s{{0,8}})(?P<unit>{UNIT}){END_OR_STROKE}", _FLAGS)
_SIDE_UNIT = re.compile(r"(?P<tie>)(?P<unit>mm|cm|m)(?=[xX\u00d7]\d)")
_NO_MORE = re.compile(r"\s+(?:more|less|later|longer|fewer|greater|other|further)\b", _FLAGS)
_TAIL = re.compile(r"[A-Za-z][\w\u00b2\u00b3]*")
#: "Section 12 M", "clause 4 l": the letter can be a part of the number.
_REFERENCE = re.compile(
    r"\b(?P<w>(?:sub-?)?(?:sections?|clauses?|articles?|tables?|figures?|fig|annex|appendix|chapters?|paragraphs?|para|pages?|sheets?|parts?|items?|notes?|schedules?|"
    r"drawings?|dwg|details?|levels?|zones?|floors?|phases?|activity|activities|tasks?|lots?|packages?|revision|rev|volumes?|grids?|division|no|nos|number|cl|sec|art)(?<!\d no)(?<!\d nos)(?<!\dno))\b\.?"
    r"[\s:\-]{0,3}(?:(?:no|nos|number)\b\.?\s{0,3})?$", _FLAGS)
_SYMBOL = re.compile(r"(?<![A-Za-z])(?P<s>f\s?['\u2018\u2019\u2032`]?\s?c['\u2018\u2019\u2032`]?[kum]?|f['\u2018\u2019\u2032`]?[yu][kd]?)(?![A-Za-z])"
                     r"(?:\s*(?:[=:\u2265\u2264<>]|\b(?:is|of|shall|must|be|to|not|no|less|more|than|at|least|most|minimum|maximum|min|max)\b\.?))*\s*$", _FLAGS)
_VULGAR = re.compile(r"(?:(?<![\w.,/])\d+\s?)?[\u00bc-\u00be\u2150-\u215e]")
#: What a figure is written on with: "3 375", "25-30", "10 to 15", "300x300".
_WRITTEN_ON = re.compile(r"(?: \d{3}(?!\d))*(?:[.,]\d+)?(?:\s?(?:-|\u2013|\u2014|to|x|X|\u00d7|by)\s?[+\-\u2212]?\d+(?:[.,]\d+)*)*")
_JOINING = re.compile(r"\s*(?P<s>-|\u2013|\u2014|to|through|till|and|\u00b1|\+/-|\+/\u2212|x|\u00d7|\*|by|:)\s*", _FLAGS)
_BETWEEN = re.compile(r"\bbetween\s+(?:[^\s\d]{1,12}\s+){0,2}$", _FLAGS)
#: "one of the parties", "at one another": no count.
_NO_COUNT = re.compile(r"\s*(?:$|[^\w\s]|(?:of|or|and|another|who|which|that|such|side|party|hand|is|are|shall|may|must|will|can|has|more)\b)", _FLAGS)
_CLUSTER = re.compile(r"[^\s,;()\[\]{}\"\u201c\u201d|]+")
_FRACTION = "the figure is written as a fraction or beside a slash"
_TOLERANCE = ("\u00b1", "+/-", "+/\u2212")
Row = dict[str, Any]


def _money(row: Row, coin: str) -> None:
    row["kind"], row["currency"] = "money", re.sub(r"\s+", " ", coin.strip().rstrip("."))


def _is_reference(text: str, at: int) -> re.Match[str] | None:
    return _REFERENCE.search(text[max(0, at - 30):at])


class _Sentence:
    """One sentence while it is read."""

    def __init__(self, text: str, hand: Hand) -> None:
        self.text, self.hand = text, hand
        self.small = bool(re.search(r"[a-z]{3}", text))  # a line of capitals writes a metre as M
        self.held = Places(len(text))
        self.rows: list[Row] = []
        self.figures: list[Row] = []  # those that can be written together with the next one
        self.words = worded(text) if ANY_WORD.search(text) else []
        self.word_starts = {start: n for n, (start, _e, _v) in enumerate(self.words)}
        self.word_ends = {end: n for n, (_s, end, _v) in enumerate(self.words)}
        self.repeated: set[int] = set()
        self.unsure = 0  # up to where a group behind a stroke is in doubt, all its numbers

    def add(self, start: int, end: int, **fields: Any) -> Row:
        row: Row = {"at": (start, end), "kind": "figure", "value": None, "unit": None, "currency": None, **fields}
        self.held.take(start, end)
        self.rows.append(row)
        return row

    def reach(self, row: Row, end: int) -> None:
        row["at"] = (row["at"][0], end)
        self.held.take(*row["at"])

    def coin_before(self, at: int) -> re.Match[str] | None:
        """The currency in front of a figure, where it is not the one of the figure before it: "5,000 SAR 6,000 SAR"."""
        coin = _COIN_BEFORE.search(self.text[max(0, at - 40):at])
        return coin if coin and self.held.free(at - len(coin.group(0)), at) else None

    def coin_after(self, end: int) -> re.Match[str] | None:
        after = _COIN_AFTER.match(self.text, end)
        return after if after and self.held.free(end, after.end("c")) else None

    def behind_a_stroke(self, written: str, stroke: int, end: int) -> str:
        whole = _WRITTEN_ON.match(self.text, end).end()
        said = self._behind_a_stroke(written, stroke, end, whole)
        self.unsure = whole if said == "doubt" else self.unsure
        return said

    def _behind_a_stroke(self, written: str, stroke: int, end: int, whole: int) -> str:
        """"pair" where the figure behind a stroke is the second of a pair ("5,000 USD net/18,750 SAR net", "50 mm max/25 mm
        min"): it has a currency or unit of its own, and a measured figure stands up to three words before the stroke.
        Without that one
        it is "doubt": a figure or part of a code ("max./25 mm", "Budget/2024 SAR"), and it is told. "" where nothing measures it."""
        text = self.text
        factor, behind = times_behind(text, whole)
        if factor == 1:
            short = short_times(text, whole, True)
            known = self.coin_after(short.end()) if short else None
            behind = short.end() if short and known and not known.group("next") else behind
        coin = self.coin_after(behind)
        coin = coin if coin and not coin.group("next") else None
        m = None if coin else _UNIT_AFTER.match(text, behind)
        unit = unit_of(m.group("unit")) if m and not any(c in "\r\n\f" for c in m.group("tie")) else None
        if not coin and (not unit or unit[0] == "count"):
            return ""
        if coin and re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", written):
            return "pair"
        if not self.figures:
            return "doubt"
        between = text[self.figures[-1]["at"][1]:stroke]
        words = len(between.split())
        measured = [f for f in self.figures if (f["currency"] if coin else f["unit"]) and not re.search(r"[,;:.\r\n]\s", text[f["at"][1]:stroke])]
        if words > 3 or not measured or re.search(r"[,;:.\d]", between):
            return "doubt"
        # "1800 mm max/2000 mm min", and not "40 hours in Mar/2027 days"
        year = behind == end and re.fullmatch(r"(?:19|20)\d\d", written)
        return "pair" if not year or (words <= 1 and (coin or any(f["kind"] == unit[0] for f in measured))) else "doubt"

    # ── one figure ───────────────────────────────────────────────────────────

    def figure(self, m: re.Match[str]) -> int:
        """Reads the figure at ``m``; the place behind it where the next one can start."""
        text = self.text
        start, end = m.span()
        written, before = m.group(0), text[start - 1:start]
        last = self.figures[-1]["at"][1] if self.figures else -1
        coin, sign, pm, stroke = self.coin_before(start), False, False, ""
        if coin and coin.group("per") and before.isalpha():
            coin = None  # the 3 of "USD per m3"
        # "USD 45-90M": the currency of the one end is the other's too
        shared = bool(self.figures and self.figures[-1]["currency"] and start - last <= 14 and _JOINING.fullmatch(text[last:start]))
        if before == "/" and (last < 0 or text[last:start - 1].strip()):
            stroke = self.behind_a_stroke(written, start - 1, end)
        elif start < self.unsure:
            stroke = "doubt"
        if (before.isalpha() and before not in "\u00d8\u00f8\u03a6\u03c6" and not coin and not (before in "xX" and last == start - 1)) or before == "_" or (before == "/" and not stroke and (last < 0 or bool(text[last:start - 1].strip()))) \
                or (before == "." and text[start - 2:start - 1].isdigit()):
            return end  # "A101", "A/101": a code; the 50 of "40 mm/50 mm" is a figure
        if before and before in "-\u2212\u2013\u2014+":
            behind = text[start - 2:start - 1]
            stroke = self.behind_a_stroke(written, start - 2, end) if behind == "/" else stroke
            if text[max(0, start - 3):start] in _TOLERANCE:
                pm = True
            elif last == start - 1 or (last >= 0 and not text[last:start - 1].strip()):
                pass  # the other end of a range
            elif behind == "/" and ((last >= 0 and not text[last:start - 2].strip() and (self.figures[-1]["unit"] or self.figures[-1]["currency"] or text[self.figures[-1]["at"][0]] == "+"))
                                    or stroke):
                sign = before != "+"  # "+5 mm/-3 mm", "+50 \u00b0C /-10 \u00b0C", "50 \u00b0C max/-10 \u00b0C min"
                start -= 1
            elif behind.isalnum() or (behind and behind in "-_./)"):
                return end  # "A-101", "HA-2"
            elif before in "-\u2212+":
                sign = before != "+"
                start -= 1
                coin = self.coin_before(start)
        elif before == "\u00b1":
            pm = True
        if re.fullmatch(r"0\d+", written):
            return end  # "03300" is the number of something: it is listed as a code
        if re.fullmatch(r"\d+(?:\.\d+){2,}", written) and not grouped_by_points(written):
            ref = _is_reference(text, start)
            self.figures.append(self.add(start - (len(ref.group(0)) if ref else 0), end, kind="reference", value=written))
            return end

        place = start - (len(coin.group(0)) if coin else 0)
        whole, why, may = written, "", []
        if "/" in written and self.figures and text[last:start] == " " and self.rows[-1] is self.figures[-1] and self.figures[-1]["kind"] == "figure" and self.figures[-1]["value"] is not None:
            place = self.rows.pop()["at"][0]  # "1 1/2 inch"
            self.figures.pop()
        gap = _GAPPED.match(text, end) if re.fullmatch(r"[1-9]\d{0,2}", written) else None
        if gap and self.held.free(end, gap.end()):
            end, why = gap.end(), "a gap in the figure: it can be one figure or more"
            may = [Decimal((written + gap.group(0)).replace(" ", "").replace(",", "."))]

        spelled, begin, end = self.said_twice(start, end)
        if begin < start:
            place = min(place, begin)
            front = None if coin else self.coin_before(place)
            if front:
                coin, place = front, place - len(front.group(0))

        parts = in_parts(text, start, end, self.hand)
        if parts:
            end, together = parts
            row = self.add(place, end, why="the number is written in several parts, one after the other", _factor=1)
            if together is not None:
                row["may_be"] = [number(together)]
            after = None if coin else self.coin_after(end)
            after = after if after and not after.group("next") else None
            if after:
                self.reach(row, after.end("c"))
            self.priced(row, coin, after)
            self.unit_behind(row)
            self.figures.append(row)
            return row["at"][1]

        factor, end = times_behind(text, end)
        doubt, near = "", None
        if factor == 1:
            short = short_times(text, end, bool(coin) or shared)
            if short:
                letters, glued = short.group("l"), not short.group("gap")
                known = self.coin_after(short.end())
                priced, kind = bool(coin) or shared or bool(known and not known.group("next")), letters.lower()
                if kind in ("bn", "mio", "mln", "mrd") or (priced and (kind in ("k", "mn", "tn", "cr") or (glued and letters in ("M", "m", "MM", "B", "b")))):
                    factor, end = SHORT_TIMES[kind], short.end()
                elif priced or (letters == "M" and self.small) or letters in ("k", "K", "mn", "tn"):
                    doubt, end = letters, short.end()

        value, reason, ways = (None, why, may) if why else amount(whole, self.hand, bool(coin) or shared, factor > 1)
        after = None if coin else self.coin_after(end)
        if after and after.group("next"):
            # "5,000 SAR 6,000": the currency is this one's only when the next figure has one behind it too, or a unit
            following = _FIGURE.search(text, after.end() - 1)
            other = _COIN_AFTER.match(text, following.end()) if following else None
            measured = _UNIT_AFTER.match(text, following.end()) if following else None
            near, after = after, after if (other and not other.group("next")) or (measured and len(measured.group("unit")) > 1) else None
        if value is not None and spelled is not None and spelled not in (value, value * factor):
            value, reason = None, "the words and the figure beside them do not say the same number"
        if value is not None and doubt:
            if not coin and not after and not shared and _is_reference(text, start):
                may, reason = [value], "it can be the number of a part of a document, with its letter"
            else:
                may, reason = [value, value * SHORT_TIMES[doubt.lower()]], f"{doubt} can stand for a multiplier" + (" or for a unit" if unit_of(doubt) else "")
            value = None
        elif value is not None:
            value *= factor
            if too_large(value):
                value, reason = None, "larger than any quantity"
        elif ways:
            may = [w * factor for w in ways]
        if value is not None and stroke == "doubt":
            value, reason, may = None, "behind a stroke: a figure of its own, or part of a code", [-value if sign else value]
        if value is not None and sign:
            value = -value
        end = after.end("c") if after else end

        row = self.add(place, end, value=value, _factor=factor, **({"why": reason} if reason else {}), **({"may_be": [number(v) for v in may]} if may and value is None else {}))
        if pm:
            row["plus_or_minus"] = True
        self.priced(row, coin, after)
        if near and not after:
            row["currency_in_doubt"] = near.group("c")
        if not doubt:
            self.unit_behind(row)
        elif row["currency"]:
            self.per_behind(row)
        if row["unit"] is None and row["currency"] is None and factor == 1 and not doubt and not stroke and "it can be the number" not in row.get("why", "") and self.no_figure(row, start, written, value, reason):
            return end
        if row["kind"] in ("figure", "pressure", "reference"):
            symbol = _SYMBOL.search(text[max(0, start - 60):start])
            if symbol:
                row["symbol"] = re.sub(r"\s", "", symbol.group("s"))
        self.figures.append(row)
        return row["at"][1]

    def said_twice(self, start: int, end: int) -> tuple[Decimal | None, int, int]:
        """(the number in words beside the figure, where both start, where both end): "fourteen (14) days", "14 (fourteen)
        days"."""
        text = self.text
        opened = re.search(r"\s*\(\s*$", text[max(0, start - 6):start])
        closed = re.match(r"\s*\)", text[end:end + 6])
        n = self.word_ends.get(start - len(opened.group(0))) if opened and closed else None
        if n is not None and self.words[n][2] is not None and self.held.free(self.words[n][0], start):
            self.repeated.add(n)
            return self.words[n][2], self.words[n][0], end + len(closed.group(0))
        opened = re.match(r"\s*\(\s*", text[end:end + 6])
        n = self.word_starts.get(end + len(opened.group(0))) if opened else None
        if n is not None and self.words[n][2] is not None:
            closed = re.match(r"\s*\)", text[self.words[n][1]:self.words[n][1] + 6])
            if closed:
                self.repeated.add(n)
                return self.words[n][2], start, self.words[n][1] + len(closed.group(0))
        return None, start, end

    def priced(self, row: Row, coin: re.Match[str] | None, after: re.Match[str] | None) -> None:
        if coin and coin.group("c") in _WORDS_TOO and not self.small:
            row["currency_in_doubt"] = coin.group("c")
        elif coin or after:
            _money(row, (coin or after).group("c"))
            if coin and "(" in coin.group(0) and self.text[row["at"][1]:row["at"][1] + 1] == ")":
                self.reach(row, row["at"][1] + 1)
            if coin and coin.group("per"):
                row["per"] = unit_of(coin.group("per"))[1]

    def unit_behind(self, row: Row) -> None:
        """The unit behind a figure, and what it is for each of."""
        text = self.text
        start, end = row["at"]
        m = (_SIDE_UNIT.match(text, end) or _UNIT_AFTER.match(text, end)) if row["currency"] is None else None
        unit = unit_of(m.group("unit")) if m and self.held.free(end, m.end()) else None
        if m and unit:
            written, tie, value = m.group("unit"), m.group("tie"), row["value"]
            broken = any(c in "\r\n\f" for c in tie)
            if unit[0] == "count":
                bare = written.lower() == "no" and not re.match(r"\s*(?:of\b|$|[,;)])", text[m.end():m.end() + 6])
                if broken or tie == "-" or _NO_MORE.match(text, m.end()) or (isinstance(value, Decimal) and value != value.to_integral_value()):
                    return
                if bare:  # "12 no doors", "in zone 3 no work"
                    row["unit_in_doubt"] = written
                    return
            if broken and written[0].isupper() and written.isalpha() and len(written) > 3:
                return  # "in Section 5" / "Minutes of the meeting"
            if written == "T" and self.small:  # "T16@150 T&B"
                row["unit_in_doubt"] = written
                return
            why = ""
            if len(written) == 1 and (written.isupper() or value is None or value == value.to_integral_value()) and _is_reference(text, start):
                why = "it can be the number of a part of a document, with its letter"
            elif written in ("mW", "mPa"):
                why = f"{written} is a thousandth of the unit, and is often written for a million of it"
            elif text[m.end():m.end() + 1] == "/" and not self.stands_before_a_stroke(written, m.end()):
                return  # "5 m/s2a", "0.35 W/m2K", "0.45 W/C": listed whole, or left out as letters
            self.reach(row, m.end())
            if why:
                row.update(value=None, unit_in_doubt=written, why=why, **({"may_be": [number(value)]} if isinstance(value, Decimal) else {}))
                return
            row["kind"], row["unit"], row["_scale"] = unit
        elif row["currency"] is None and text[end:end + 1] and text[end] in "'\"\u2032\u2033":
            row["unit_in_doubt"] = text[end]
            self.reach(row, end + 1)
        elif row["currency"] is None and re.match(r"\s{0,2}min\b", text[end:end + 6]):
            row["unit_in_doubt"] = "min"  # minutes, or a minimum
        if row["currency"] or row["unit"]:
            self.per_behind(row)

    def stands_before_a_stroke(self, unit: str, at: int) -> bool:
        """Whether the unit in front of the stroke at ``at`` is read as it stands: behind the stroke is a figure, a sum, a
        unit, a word such as "bag" or a code such as "DN100". One letter before a word that is no unit is an abbreviation."""
        per = _PER.match(self.text, at)
        if not per or self.sum_at(per.start("u")) or unit_of(per.group("u")):
            return True
        return len(unit) > 1 and bool(_CAN_BE_UNDER.fullmatch(per.group("u")) or re.fullmatch(r"[A-Z]{1,3}\d+", per.group("u")))

    def sum_at(self, at: int) -> bool:
        """Whether a sum begins at ``at``: "SAR 3,750,000", "US dollars 5", "one million riyals", or a figure in words: "four
        feet". The hundred of "SAR 40/hundred bricks" is none."""
        if at in self.word_starts:
            _start, end, value = self.words[self.word_starts[at]]
            return bool(_COIN_AFTER.match(self.text, end)) or (value is not None and _TAIL.match(self.text, at).group(0).lower() not in WORD_TIMES)
        figure = _FIGURE.search(self.text, at, at + 40)
        starts = [figure.start()] if figure else []
        starts += [start for start in range(at, at + 40) if start in self.word_starts][:1]
        for start in starts:
            front = self.text[at:start].rstrip("-\u2212+\u00b1")
            coin = _COIN_BEFORE.search(front)
            if coin and (coin.start() == 0 or (_WHOSE.fullmatch(front[:coin.start()]) and re.fullmatch(_COIN_WORD, coin.group("c"), _FLAGS))):
                return True
        return False

    def per_behind(self, row: Row) -> None:
        end = row["at"][1]
        per = _PER.match(self.text, end) if "per" not in row else None
        if per and self.held.free(end, per.end()):
            known, sign = unit_of(per.group("u")), self.text[end:per.end()].strip().lower()
            if self.sum_at(per.start("u")):
                if sign.startswith("per"):
                    row["_per_sum"] = per.start("u")  # "SAR 100 per USD 26.67": both are sums
                return
            if not known and not _CAN_BE_UNDER.fullmatch(per.group("u")):
                return  # "16 mm / T16"
            if sign.startswith(("/", "per")) or (known and known[0] in ("time", "working time", "calendar period")):
                row["per"] = known[1] if known else per.group("u")
                self.reach(row, per.end())

    def no_figure(self, row: Row, start: int, written: str, value: Decimal | None, reason: str) -> bool:
        """What a figure without unit and currency is by the letters around it. True where it is no figure of its own: it is
        then read with the codes, or listed here."""
        text = self.text
        place, end = row["at"]
        tail = _TAIL.match(text, end)
        tail = tail if tail and text[end - 1] != ")" and self.held.free(end, tail.end()) else None
        if tail or (text[end:end + 1] == "-" and (text[end + 1:end + 2].isupper() or text[end + 1:end + 2] == "_")):
            said = tail.group(0) if tail else ""
            if re.match(r"[xX]\d", said):
                return False  # "600x400"
            self.rows.pop()
            self.held.taken[place:end] = b"\x00" * (end - place)
            if len(said) > 1 and not re.fullmatch(r"st|nd|rd|th", said, _FLAGS) and (len(said) > 5 or not any(c.isdigit() for c in said)):
                self.add(place, tail.end(), why="the letters behind the figure are no unit known here")
            return True
        if row.get("plus_or_minus"):
            return False
        ref = _is_reference(text, start)
        label = not text[:start].strip() and re.fullmatch(r"\d+\.\d+", written) and re.match(r"\s+[A-Z]", text[end:end + 3])
        if ref or label:
            front = start - len(ref.group(0)) if ref else start
            row.update(at=(front if self.held.free(front, start) else start, end), kind="reference", value=text[start:end])
            row.pop("why", None)
            row.pop("may_be", None)
            self.held.take(*row["at"])
        return False

    # ── the numbers in words, and the rest ───────────────────────────────────

    def in_words(self) -> None:
        text = self.text
        for n, (start, end, value) in enumerate(self.words):
            if n in self.repeated or not self.held.free(start, end):
                continue
            row: Row = {"at": (start, end), "kind": "figure", "value": value, "unit": None, "currency": None, "in_words": True, "_factor": 1}
            if value is None:
                row["why"] = "the figure is written in words that are no whole number"
                joined = re.match(r"\s+(?:of\s+)?an?(?=\s)", text[end:end + 8], _FLAGS)
                row["at"] = (start, end + len(joined.group(0))) if joined else row["at"]
            coin, after = self.coin_before(start), self.coin_after(end)
            after = after if after and not after.group("next") else None
            if coin:
                row["at"] = (start - len(coin.group(0)), row["at"][1])
            elif after:
                row["at"] = (row["at"][0], after.end("c"))
            taken = bytes(self.held.taken[slice(*row["at"])])
            self.priced(row, coin, after)
            self.unit_behind(row)
            if value == 1 and row["unit"] is None and row["currency"] is None and _NO_COUNT.match(text, row["at"][1]):
                self.held.taken[row["at"][0]:row["at"][0] + len(taken)] = taken
                continue  # "one of the parties"
            self.held.take(*row["at"])
            self.rows.append(row)
            self.figures.append(row)

    def codes(self) -> None:
        """What holds a digit and was not taken is named all the same, so that nothing goes missing in silence."""
        text, taken = self.text, self.held.taken
        for m in _CLUSTER.finditer(text):
            if not any(c.isdigit() for c in m.group(0)):
                continue
            at = m.start()
            while at < m.end():
                if taken[at]:
                    at += 1
                    continue
                to = taken.find(1, at, m.end())
                to = m.end() if to < 0 else to
                if any(c.isdigit() for c in text[at:to]):
                    start, end = _trim(text, at, to)
                    self.add(start, end, kind="code", value=text[start:end])
                at = to


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    while end > start and not (text[end - 1].isalnum() or text[end - 1] in "%\u00b0\u00b2\u00b3"):
        end -= 1
    while start < end and not text[start].isalnum():
        start += 1
    return start, end


# ── Figures that are written together ────────────────────────────────────────


def _like(a: Row, b: Row) -> bool:
    """Whether two figures can be the ends of one range: of one kind, or one of them says nothing of its kind."""
    if a["kind"] == b["kind"]:
        return a["currency"] == b["currency"]
    return "figure" in (a["kind"], b["kind"])


def _end(row: Row) -> dict[str, Any]:
    return {"value": number(row["value"]), "unit": row["unit"], "currency": row["currency"]}


def _join(text: str, figures: list[Row]) -> None:
    """Two figures of a range, a size and its tolerance, the sides of a thing: each one keeps what it is written together
    with. The unit at one end of a range is the other's too; a multiplier at one end is in doubt at the other."""
    at = 0
    while at + 1 < len(figures):
        a, b = figures[at], figures[at + 1]
        sign = _sign_between(text, a, b)
        if not sign or (sign == "and" and not _BETWEEN.search(text[max(0, a["at"][0] - 40):a["at"][0]])):
            at += 1
            continue
        if sign in ("x", "\u00d7", "*", "by", ":"):
            group = [a, b]
            while at + len(group) < len(figures) and _sign_between(text, group[-1], figures[at + len(group)]) == sign:
                group.append(figures[at + len(group)])
            raw = _flat(text[a["at"][0]:group[-1]["at"][1]])
            for row in group:
                row["together"] = {"as": sign, "raw": raw}
                if row["unit"] is None and row["kind"] == "figure" and group[-1]["unit"] and sign != ":":
                    row["unit_in_doubt"] = group[-1]["unit"]
            at += len(group)
            continue
        tolerance = sign in _TOLERANCE or b.get("plus_or_minus", False)
        if not tolerance and not _like(a, b):
            at += 1
            continue
        raw, both = _flat(text[a["at"][0]:b["at"][1]]), isinstance(a["value"], Decimal) and isinstance(b["value"], Decimal)
        downwards = both and a["value"] > b["value"] and sign in "-\u2013\u2014" and not a["unit"] and not a["currency"]
        if a["kind"] == "reference" and b["kind"] == "figure":
            b.update(kind="reference", value=text[slice(*b["at"])])
            b.pop("why", None)
        for one, other in ((a, b), (b, a)):
            if one["kind"] == "figure" and other["kind"] not in ("figure", "reference") and not downwards:
                one.update(kind=other["kind"], unit=other["unit"], currency=other["currency"], _scale=other.get("_scale"), unit_from="the other end")
            factor = other.get("_factor", 1)
            if factor > 1 and one.get("_factor", 1) == 1 and not tolerance and isinstance(one["value"], Decimal) and abs(one["value"]) < 1000:
                one["may_be"] = [number(one["value"]), number(one["value"] * factor)]
                one.update(value=None, why="the word for thousands or millions stands beside the other end only: it can be meant for both")
        if tolerance:
            b["plus_or_minus"] = True
            a["together"] = b["together"] = {"as": "size and tolerance", "raw": raw}
        elif downwards or (sign in "-\u2013\u2014" and a["kind"] in ("figure", "reference") and a["kind"] == b["kind"]):
            a["together"] = b["together"] = {"as": "joined by a hyphen", "raw": raw}
        else:
            a["together"] = b["together"] = {"as": "range", "raw": raw, "from": _end(a), "to": _end(b)}
        at += 2


def _sign_between(text: str, a: Row, b: Row) -> str:
    gap = text[a["at"][1]:b["at"][0]]
    joined = _JOINING.fullmatch(gap) if len(gap) <= 14 else None
    return joined.group("s").lower() if joined else ""


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def read_figures(text: str, hand: Hand) -> list[Row]:
    """The rows of one sentence in the order written: ``at`` (start, end), ``kind``, ``value``, ``unit``, ``currency``, and
    ``why`` where the number is not certain."""
    one = _Sentence(text, hand)
    for start, end, fields in standards_in(text, one.held):
        one.add(start, end, **{"kind": "standard", **fields})
    for start, end, fields in dates_in(text, one.held):
        one.add(start, end, **fields)
    for start, end, fields in grades_in(text, one.held):
        one.add(start, end, **{"kind": "grade", **fields})
    for m in _VULGAR.finditer(text):
        if one.held.free(m.start(), m.end()):
            one.unit_behind(one.add(m.start(), m.end(), why=_FRACTION))
    at = 0
    while m := _FIGURE.search(text, at):
        if one.held.free(m.start(), m.end()):
            at = max(m.end(), one.figure(m))
        else:  # the 3600 of "25 N/mm2/3600 psi": its first digit is the unit's
            free = one.held.taken.find(0, m.start(), m.end())
            at = free if free > m.start() else m.end()
    one.in_words()
    one.figures.sort(key=lambda r: r["at"])
    for row, under in zip(one.figures, one.figures[1:]):
        if "_per_sum" in row:
            row["per"] = _flat(text[row["_per_sum"]:under["at"][1]])  # the sum under the line is a row of its own too
    _join(text, one.figures)
    one.codes()
    one.rows.sort(key=lambda r: r["at"])
    return one.rows


def finished(row: Row, text: str) -> Row:
    """The row as it is given: its number plain, its value in the base unit, its text as written."""
    out: Row = {"kind": row["kind"], "value": number(row["value"]), "unit": row["unit"], "currency": row["currency"], "raw": _flat(text[slice(*row["at"])])}
    if isinstance(row["value"], Decimal) and row.get("_scale") is not None:
        out["base_value"], out["base_unit"] = number(row["value"] * row["_scale"]), base_unit(row["kind"])
    for name in ("per", "in_words", "plus_or_minus", "symbol", "without_year", "body_from", "unit_from", "unit_in_doubt", "currency_in_doubt", "together", "may_be"):
        if name in row:
            out[name] = row[name]
    if row.get("why"):
        out["reason"] = row["why"]
    return out
