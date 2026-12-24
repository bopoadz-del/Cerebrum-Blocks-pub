"""The lead times a document gives for equipment.

A lead time is a time the document itself calls one: it stands with the words "lead time" in a sentence that names whose
it is, or in the column headed "Lead time" of the row that names the equipment, in the same table: an empty row, a title or
another heading ends what that heading holds for. No other time is one, however near it
stands to a name: not a warranty, a term of payment, a test, a date of delivery. The reading knows the ordinary ways of
writing it and takes nothing else; what it cannot place is given back as text, for a reader to judge.
"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

# ---------------------------------------------------------------------------------------------------------------- a time
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:[.,]\d+)?"
_UNIT = r"(?:(?:calendar|working|business)\s+)?(?:days?|weeks?|wks?|months?|years?|yrs?)"
#: As a document writes it: "22 weeks", "20-week", "1,200 days", "12.5 weeks", "8 to 10 weeks" (the longer), "30 working days".
_T = rf"(?<![\w.,])(?:{_NUMBER}\s*(?:to|or|-|–|—)\s*)?{_NUMBER}[\s-]*{_UNIT}\b"
TIME = re.compile(_T, re.I)
_PARTS_OF_TIME = re.compile(rf"(?P<number>{_NUMBER})[\s-]*(?P<unit>{_UNIT})$", re.I)
#: Calendar days in one. A month and a working day are no fixed number of them: such a time is named, not converted.
_DAYS = {"day": 1, "calendar day": 1, "week": 7, "wk": 7, "calendar week": 7}


def days_of(time: str) -> Optional[float]:
    """The calendar days of a time, or None where its unit is no fixed number of them."""
    parts = _PARTS_OF_TIME.search(time.strip())
    per = _DAYS.get(" ".join(parts.group("unit").lower().split()).removesuffix("s")) if parts else None
    if per is None:
        return None
    number = re.sub(r",(?=\d{3}(?!\d))", "", parts.group("number")).replace(",", ".")
    days = round(float(number) * per, 6)
    return int(days) if days == int(days) else days


# ------------------------------------------------------------------------------------------------------- the words around
_LEAD = r"\blead[\s-]*times?\b"
LEAD = re.compile(_LEAD, re.I)
#: What may stand before "lead time" and leave it the whole one: "delivery lead time". "Shipping lead time" is a part of it.
_KIND = (r"(?:an?|the|its|their|long|estimated|expected|quoted|typical|total|overall|standard|current|delivery|procurement|supply|supplier|"
         r"order|minimum|maximum|min\.?|max\.?|average|approximate|approx\.?|indicative|anticipated|stated|normal|usual|equipment|item)")
_FROM = (r"(?:(?:from|after|ex|upon|on)[\s-]+(?:the\s+)?(?:(?:date|receipt|placement)\s+of\s+)?(?:the\s+)?(?:purchase\s+)?"
         r"(?:order|works|factory|po|approval|award)|aro)\b")
#: What may stand between "lead time" and its time.
_LINK = (rf"(?:\s*(?:[:=~≈<>≤≥(–—-]|{_FROM}|(?:(?:shall|must|will|should|may)\s+)?(?:not\s+(?:to\s+)?exceed(?:ing)?|(?:not|no)\s+(?:more|less)\s+than)\b|"
         r"(?:is|are|of|be|shall|will|to\s+be|stands\s+at|estimated|expected|quoted|stated|given|currently|now|as|at|an?|the|approximately|"
         r"approx\.?|about|around|circa|ca\.|up\s+to|at\s+least|at\s+most|minimum|maximum|max\.?|min\.?|roughly|typically)(?!\w)))")
#: What may follow a time that is said whole. "20 weeks longer", "20 weeks shipping", "20 weeks or 26 weeks" are something else.
_WHOLE = re.compile(
    r"(?!\W*(?:or|but|if|unless|plus|minus|less|more|longer|shorter|to|\+)(?!\w))"
    r"(?=['’]?\s*(?:$|[^\w\s'’-]|[-–—](?!\w)|(?:for|from|after|upon|on|once|and|with|each|ex|in|at|by|per|subject|including|incl|excluding|excl|"
    r"approx|approximately|max|maximum|min|minimum|aro|is|are|applies|apply|while|whereas|as)\b))", re.I)
_SECOND_TIME = re.compile(rf"\s*(?:[^\w\s,;.(]\s*|(?:and|now|then)\s+)+(?P<time>{_T})", re.I)
#: Words that make the thing named another one than the equipment: what stands before the name, or on its row.
_NOT_BEFORE = re.compile(r"\b(?:of|for|with|without|by|than|and|or|except|excluding|not|no|never|to|from|in|on|at|near|per|if|whether|unless|"
                         r"previous|former|old|superseded)\b|\bnon-", re.I)
_PIECE = re.compile(r"\b(?:spares?|parts?|components?|accessor(?:y|ies)|kits?|install(?:ation|ing)?|commissioning|test(?:s|ing)?|removal|maintenance|"
                    r"servic(?:e|es|ing)|repairs?|drawings?|design|approvals?|submittals?|foundations?|rooms?|pumps?|tanks?|batter(?:y|ies)|oil|fuel|"
                    r"filters?|compressors?|controls?|controllers?|panels?|cables?|piping|enclosures?|canop(?:y|ies)|shipping|transport)\b", re.I)
_PIECE_COLUMN = re.compile(r"\b(?:components?|parts?(?!\W*(?:no|number|#|code))|spares?|accessor(?:y|ies)|sub-?items?|activit(?:y|ies)|tasks?|services?)(?!\w)", re.I)
_REMARKS = re.compile(r"\b(?:remarks?|notes?|comments?)\b", re.I)

_DET = r"(?:the|an?|each|every|all|both|any|this|that|these|those|our|your|one|two|three|four|five|six)"
_SIZE = (r"(?:kva|mva|va|kw|mw|w|kv|v|a|tr|rt|tons?|tonnes?|hz|btu|btuh|nos?\.?|pcs|units?|sets?|systems?|packages?|plants?|x|phase|ph|rpm|"
         r"type\s+\w{1,3}|model\s+\S+)(?![\w])")
_FUNCTION = (r"(?:is|are|was|were|be|has|have|had|shall|will|should|must|may|can|needs?|requires?|comes?|carr(?:y|ies)|which|that|who|and|or|but|"
             r"of|for|from|to|in|on|at|by|as|with|without|within|after|before|per|each|both|its|their|while|whereas|applies|apply)\b")
_GIVEN = r"(?:shall|will|must|should|to|please)\s+(?:supply|provide|order|procure|furnish|purchase|buy|install|deliver)"
#: What may stand before the clause that names the equipment and leaves it the subject.
_BEFORE = re.compile(rf"^(?:.*\b(?:that|whereas|while|where|because|since|{_GIVEN}|allow\s+for)\s+|\s*(?:supply|provide|order|procure|furnish|purchase|"
                     r"install|deliver)\s+(?:and\s+(?:install|deliver)\s+)?|\s*(?:and|while|whereas|but|or)\s+)", re.I | re.S)
_HAS = (r"(?:(?:,\s*)?(?:which|that)\s+)?(?:(?:shall|will|must|may)\s+)?(?:has|have|needs?|requires?|with|is\s+on|are\s+on|comes?\s+with|is\s+with|on|"
        r"is\s+subject\s+to|are\s+subject\s+to|carr(?:y|ies))")
_SENTENCE = re.compile(r"(?<!\bno)(?<!\bnos)(?<!approx)(?<!\bmax)(?<!\bmin)(?<!\bincl)(?<!\bexcl)(?<!\be\.g)(?<!\bi\.e)(?<!\bca)(?<!\bref)"
                       r"(?<!\bqty)(?<!\bitem)[.!?](?=\s|$)", re.I)
_CUT = re.compile(r"(?:(?<!\d),|,(?!\d))(?!\s*(?:which|that)\b)|[;(]")
_LABEL_END = re.compile(r":|\s[-–—]\s")
_ONLY_SIZE = re.compile(rf"\s*(?:(?:[\w.,/+-]*\d[\w.,/+-]*|{_SIZE})\s*)*", re.I)
#: What a thing has, beside its lead time: "generator warranty 730 days, lead time 20 weeks" is about the generator.
_HOLDS = r"(?:warrant(?:y|ies)|guarantees?|prices?|costs?|capacity|rating|output|power|weight|delivery|payment|quantity|qty\.?)"
_ONLY_FACTS = re.compile(rf"\s*(?:{_HOLDS}(?!\w))?\W*(?:is|are|of|period)?(?:\s*{_T})?(?:\s*(?:[\w.,/+-]*\d[\w.,/+-]*|{_SIZE}))*\s*", re.I)
_ORDERED = re.compile(r"\s*(?:supply|provide|order|procure|furnish|purchase|install|deliver)\s+(?:and\s+(?:install|deliver|commission)\s+)?", re.I)
_BULLET = r"\s*(?:(?:\d+|[a-z])[.)]\s+|[-–—•*·▪●]\s*)?"

_COLUMN = re.compile(rf"\W*(?:{_KIND}\s+)*{_LEAD}(?:\W*{_FROM})?\W*(?:in\s+)?(?P<unit>{_UNIT})?(?:\s*{_FROM})?\W*", re.I)
#: In the column of the lead times, a word that is an answer and no heading: "TBC", "ex stock", "sixteen weeks", "as agreed".
_ANSWER = re.compile(
    rf"\W*(?:(?:t\.?b\.?[acd]|n\W?a|nil|none|pending|open|unknown|later|varies|ready|available|stock|delivered|ordered|included|excluded|yes|no)(?!\w)"
    rf"|(?:in|ex|from|off|by|on|as|at|to|see|not|already|awaiting|under)\s+\w|(?:(?:\w+(?:teen|ty)|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|few|several|hundred)[\s-]+)+{_UNIT}\b)", re.I)
#: What a time may be of, beside the lead time: in a title or a heading it says that another list begins.
_OTHER_TIMES = re.compile(r"\b(?:warrant|guarant|pay|credit|deliver|shipping|transport|valid|maint|servic|defect|liabilit|train|install|commission|test|inspect|"
                          r"approv|respon|storage|store|shelf|notice|handover|complet|durat|period|terms?\b|autonomy|run-?time|hold|price|cost|life)", re.I)
_BARE_NUMBER = re.compile(rf"\W*(?:{_NUMBER}\s*(?:to|-|–|—)\s*)?(?P<number>{_NUMBER})\W*", re.I)


@dataclass
class LeadTimes:
    #: equipment (lower case), its days, the time as written, the sentence or row it stands in
    read: List[Tuple[str, float, str, str]] = field(default_factory=list)
    #: sentences and rows with a lead time in them that was given to no equipment
    not_placed: List[str] = field(default_factory=list)


def _blank(match: re.Match) -> str:
    return " " * len(match.group(0))


class LeadTimeReader:
    def __init__(self, equipment: Iterable[str]):
        names = "|".join(re.escape(name) for name in sorted(equipment, key=len, reverse=True))
        self.known = re.compile(rf"\b(?P<equipment>{names})(?:e?s)?\b", re.I)
        size = rf"(?:\s+(?!{_T})(?:#?[\w./+-]*\d(?:[\w./+-]|,(?=\d))*|{_SIZE})|-\d[\w.-]*)"
        word = rf"(?!(?:{_DET}|{_FUNCTION})\b)(?:gas|(?!\w*s\s)[\w./&+-]+)\s+"
        # the name with what may go with it; a word that makes it another thing ("generator fuel tank") does not
        plain = (rf"(?:{_DET}\s+)?(?:{word}){{0,6}}?(?:{names})(?:e?s)?(?:['’]s?)?{size}*")
        name = (rf"{plain}(?=\s*(?:$|[^\w\s-]|-(?!\w)|{_FUNCTION}|{_T}|(?:{_KIND}\s+)*{_LEAD}))")
        self.names = rf"(?:(?:both|all)\s+)?{name}(?:\s*(?:,\s*(?:and\s+)?|\band\b|&|/|\+)\s*{name})*"
        self.subject = re.compile(rf"{_BULLET}(?P<names>{self.names})", re.I)
        self.holder = re.compile(rf"{_BULLET}(?P<names>{self.names}|{plain}(?=\s+{_HOLDS}(?!\w)))", re.I)
        self.compound = re.compile(rf"(?P<before>.*?)(?P<names>{self.names})\s*(?:{_KIND}\s+)*", re.I | re.S)
        self.owns = re.compile(rf"{_BULLET}(?P<names>{self.names})\s*{_HAS}\s+(?:{_KIND}\s+)*", re.I)
        self.is_sized = re.compile(rf"{_BULLET}(?P<names>{self.names})\s+(?:is|are)\s+{_ONLY_SIZE.pattern}(?:with|on)\s+(?:{_KIND}\s+)*", re.I)
        self.after_lead = re.compile(rf"(?:\s*\({_UNIT}\))?(?:{_LINK}*?\s*(?:of|for|on)\s+(?P<names>{self.names}))?{_LINK}*\s*(?P<time>{_T})", re.I)
        self.for_whom = re.compile(rf"\s*,?\s*(?:applies\s+to|apply\s+to|is\s+for|for|on)\s+(?:(?P<names>{self.names})|(?P<other>\S+))", re.I)
        end = r"(?=\s*(?:$|[^\w\s-]|\band\b|\bwhile\b|\bwhereas\b))"
        self.item = re.compile(rf"\s*(?:(?:for|of)\s+)?(?P<names>{self.names})\s*(?:{_LINK}\s*)?(?P<time>{_T}){end}"
                               rf"|\s*(?P<time2>{_T})\s+(?:for|applies\s+to)\s+(?P<names2>{self.names}){end}", re.I)
        self.line_item = re.compile(rf"{_BULLET}(?P<names>{self.names})\s*[:=(–—-]?\s*(?P<time>{_T})\)?\s*[.,;]?\s*", re.I)

    # ---------------------------------------------------------------------------------------------------------- answers
    def read(self, texts: Iterable[str], tables: Iterable[List[List[Any]]]) -> LeadTimes:
        out = LeadTimes()
        for text in texts:
            self._text(text, out)
        for table in tables:
            self._table([[str("" if cell is None else cell) for cell in row] for row in table], out)
        out.not_placed = list(dict.fromkeys(out.not_placed))
        return out

    def _equipment(self, names: Optional[str]) -> List[str]:
        return list(dict.fromkeys(m.group("equipment").lower() for m in self.known.finditer(names or "")))

    def _give(self, names: str, time: str, context: str, out: LeadTimes) -> bool:
        days = days_of(time)
        if days is None:
            return False
        out.read += [(equipment, days, time, context) for equipment in self._equipment(names)]
        return True

    # ------------------------------------------------------------------------------------------------------------- text
    def _text(self, text: str, out: LeadTimes) -> None:
        text = re.sub(r"[\u00a0\u2007\u2009\u202f]", " ", text).replace("\r\n", "\n")
        text = re.sub(r"(?<=[a-z,\d])[ ]*\n(?=[a-z])|(?i:(?<=\blead))\n(?=time)", " ", text)  # a sentence the page has broken
        text = re.sub(rf"(?im)^([^\n\t|]*{_LEAD}[^\n\t|\d]*)\n(?=[ ]*{_T})", lambda m: m[0] if _COLUMN.fullmatch(m[1]) else m[1] + " ", text)
        lines = text.split("\n")
        rows: List[List[str]] = []
        heading, under_lead_times = "", ""  # "Lead times" over a list: "begun", "rows" once it has one, "ended" by an empty line
        spaced = empty = False  # an empty line under the heading and between all items: so the list is written, it ends nothing
        for line in [*lines, ""]:
            cells = re.split(r"\t|\s*\|\s*", line.strip(" |") if "|" in line else line)
            if len(cells) > 1:
                rows.append(cells)
                heading, under_lead_times = "", ""
                continue
            if rows:
                self._table(rows, out)
                rows = []
            if not line.strip():
                spaced, empty = spaced or under_lead_times == "begun", True
                under_lead_times = "ended" if under_lead_times == "rows" and not spaced else under_lead_times
                continue
            spaced, empty = spaced and empty, False
            item = self.line_item.fullmatch(line) if under_lead_times else None
            if item:
                if under_lead_times == "ended" or not self._give(item["names"], item["time"], line.strip(), out):
                    out.not_placed.append(line.strip())
                under_lead_times = "ended" if under_lead_times == "ended" else "rows"
                continue
            spaced = False
            under_lead_times = "begun" if _COLUMN.fullmatch(line) else ""
            self._line(line, heading, out)
            alone = self.subject.match(line)
            heading = line if alone and not line[alone.end():].strip(" .:-–—") else ""

    def _line(self, line: str, heading: str, out: LeadTimes) -> None:
        """One paragraph or cell. ``heading``: the equipment named alone right above it, or in its row."""
        start, before = 0, (heading.strip(" .:-–—") + ":") if heading else ""
        for end in [*(m.end() for m in _SENTENCE.finditer(line)), len(line)]:
            sentence = line[start:end]
            start = end
            if not sentence.strip():
                continue
            if LEAD.search(sentence) and not self._sentence(sentence, before, out) and re.search(rf"\d|\b{_UNIT}\b", sentence, re.I):
                out.not_placed.append(sentence.strip())
            before = sentence

    def _sentence(self, sentence: str, before: str, out: LeadTimes) -> bool:
        """Whether every lead time in the sentence was given to somebody."""
        if sentence.rstrip().endswith("?"):
            return False
        # what a bracket adds is not part of the sentence, unless it is the time itself or names a piece of the thing
        text = re.sub(r"\([^()]*\)", lambda m: m.group(0) if TIME.search(m.group(0)) or LEAD.search(m.group(0)) or _PIECE.search(m.group(0))
                      or re.fullmatch(rf"\({_UNIT}\)", m.group(0), re.I) else _blank(m), sentence).rstrip(" .!")
        done, placed = 0, True
        for lead in LEAD.finditer(text):
            if lead.start() < done:
                continue
            found = self._one(text, done, lead, before)
            if not found:
                placed = False
                continue
            names, time, done = found
            placed &= self._give(names, time, sentence.strip(), out)
            while True:  # "..., 18 weeks for chillers", "..., chiller 18 weeks": the words "lead time" stand once for all
                step = re.compile(r"\s*(?:[,;(/]\s*(?:and\s+)?|and\s+)").match(text, done)
                item = self.item.match(text, step.end()) if step else None
                if not item:
                    break
                placed &= self._give(item["names"] or item["names2"], item["time"] or item["time2"], sentence.strip(), out)
                done = item.end()
        return placed

    def _one(self, text: str, start: int, lead: re.Match, before: str) -> Optional[Tuple[str, str, int]]:
        """Whose this lead time is and which time it is, with where the reading stopped; None when it cannot be told."""
        left = text[start:lead.start()]
        nothing_before = not re.sub(rf"\b{_KIND}(?!\w)", "", _CUT.split(left)[-1], flags=re.I).strip(" .:-–—")

        listed = re.compile(r"\s*(?::|is|are|of|=)?\s*").match(text, lead.end())
        first = self.item.match(text, listed.end())
        if first and nothing_before and _WHOLE.match(text, first.end("time") if first["time"] else first.end("time2")):
            return first["names"] or first["names2"], first["time"] or first["time2"], first.end()

        forward = self.after_lead.match(text, lead.end())
        backward = re.search(rf"(?P<time>{_T})['’]?\s+(?:of\s+)?(?:(?:delivery|procurement|supply)\s+)?$", left, re.I)
        if forward and backward:
            return None
        inside = None
        if not forward and not backward:  # "the 20-week generator lead time"
            inside = re.search(rf"(?P<time>{_T})\s+(?P<names>{self.names})\s*$", left, re.I)
            if not inside or not _WHOLE_COMPOUND.match(text, lead.end()):
                return None
            return inside["names"], inside["time"], lead.end()
        if forward:
            time, end = forward["time"], forward.end()
            if not _WHOLE.match(text, end):
                return None
            second = _SECOND_TIME.match(text, end)
            if second and days_of(second["time"]) != days_of(time):
                return None
        else:
            time, end = backward["time"], lead.end()
            left = left[:backward.start()]
            if not _WHOLE_COMPOUND.match(text, end):
                return None

        whom = self.for_whom.match(text, end)
        said_after = whom["names"] if whom else None
        said_between = forward["names"] if forward else None
        clause, earlier = self._clause(left)
        said_before = self._owner_in(clause)
        said = [names for names in (said_before, said_between, said_after) if names]
        if len({tuple(self._equipment(names)) for names in said}) > 1:
            return None
        if said:
            if not said_before and re.sub(rf"\b{_KIND}(?!\w)|\b(?:and|while|whereas|but|there|is|with|on|allow|assume)\b", "", clause, flags=re.I).strip(" :-–—"):
                return None  # a lead time of something else, that is for the equipment
            return said[0], time, whom.end() if said_after else end
        if whom:
            return None
        joined = re.fullmatch(rf"(?P<head>.*\S)\s+and\s+(?:has\s+|have\s+|needs?\s+)?(?:{_KIND}\s+)+", clause, re.I | re.S)
        if joined:
            owner = self._subject_of(earlier + joined["head"])
        elif not re.sub(rf"\b{_KIND}(?!\w)|\b(?:and|with|has|have|on)\b", "", clause, flags=re.I).strip(" .:-–—"):
            owner = self._owner_of(earlier if earlier.strip() else ("" if start else before))
        else:
            return None
        return (owner, time, end) if owner else None

    @staticmethod
    def _clause(left: str) -> Tuple[str, str]:
        """The words since the last comma, semicolon, colon or bracket, or since a time that "and" follows; and those before them."""
        cuts = [m.end() for m in _CUT.finditer(left)] + [m.end() for m in _LABEL_END.finditer(left)]
        cuts += [m.end(1) for m in re.finditer(rf"({_T})\s+(?:and|while|whereas|but)\s+(?!{_KIND}\s)", left, re.I)]
        cut = max(cuts, default=0)
        return left[cut:], left[:cut]

    def _owner_in(self, clause: str) -> Optional[str]:
        lead_in = _BEFORE.match(clause)
        if lead_in:
            clause = clause[lead_in.end():]
        owns = self.owns.fullmatch(clause) or self.is_sized.fullmatch(clause)
        if owns:
            return owns["names"]
        compound = self.compound.fullmatch(clause)
        if compound and not _NOT_BEFORE.search(compound["before"]) and not self.known.search(compound["before"]):
            return compound["names"] if not _NOT_BEFORE.search(self._ahead(compound["names"])) else None
        return None

    def _ahead(self, names: str) -> str:
        first = self.known.search(names)
        return names[:first.start()] if first else names

    def _owner_of(self, earlier: str) -> Optional[str]:
        """Whose a lead time is that stands without a name: that of the one thing the words right before it are about."""
        earlier = re.sub(r"^(?:[\s.,;()]*(?:and\s+)?)", "", earlier.rstrip(" .,;()"), flags=re.I)
        labels = list(_LABEL_END.finditer(earlier + " "))
        if labels:
            label = re.split(r"[,;.:](?=\s)|\s[-–—]\s", earlier[:labels[-1].start()])[-1]
            said = self.subject.fullmatch(label.rstrip())
            return said["names"] if said and not self._others(earlier[labels[-1].start():], said["names"]) else None
        ordered = _ORDERED.match(earlier)
        earlier = earlier[ordered.end():] if ordered else earlier
        pieces = _CUT.split(earlier)
        said = self.holder.match(pieces[0])
        if said and _ONLY_FACTS.fullmatch(pieces[0][said.end():]) and all(_ONLY_FACTS.fullmatch(piece) for piece in pieces[1:]):
            return said["names"]
        return self._subject_of(re.split(r";", earlier)[-1])

    def _subject_of(self, clause: str) -> Optional[str]:
        """The equipment the clause is about, where it brings in nothing else that could have a lead time."""
        said = self.holder.match(clause)
        if not said:
            return None
        rest = clause[said.end():]
        if (_CUT.search(rest) or _LABEL_END.search(rest) or self._others(rest, "") or re.search(r"\band\s+(?!(?:\w+ed|be|is|are|has|have|shall|will)\b)", rest, re.I)
                or re.search(rf"(?<!\bon)(?<!\bin)(?<!\bat)(?<!\bwithin)(?<!\bby)(?<!\bfrom)(?<!\bof)(?<!\bto)(?<!\bafter)(?<!\bbefore)(?<!\bruns)(?<!\bhas)(?<!\bhave)(?<!\bcarry)(?<!\bcarries)(?<!\bwith)"
                             r"\s(?:the|an?|this|that|these|each)\s", " " + rest, re.I)):
            return None
        return said["names"]

    def _others(self, text: str, names: str) -> bool:
        return bool(set(self._equipment(text)) - set(self._equipment(names)))

    # ------------------------------------------------------------------------------------------------------------ tables
    def _table(self, rows: List[List[str]], out: LeadTimes) -> None:
        width = max(map(len, rows), default=0)
        turned = [[row[i] for row in rows] for i in range(width)] if all(len(row) == width for row in rows) else []
        already = len(out.read)
        self._rows(rows, out)
        if len(out.read) == already:
            self._rows(turned, out)  # the equipment along the top, "Lead time" at the head of a row
        for row in rows:
            named = [cell for cell in row if self._named(cell)]
            for cell in row:
                if LEAD.search(cell) and not _COLUMN.fullmatch(cell):
                    self._line(" ".join(cell.split()), named[0] if len(named) == 1 and named[0] is not cell else "", out)

    def _rows(self, rows: List[List[str]], out: LeadTimes) -> None:
        """The rows under a heading "Lead time", up to the end of its table."""
        header: Optional[List[str]] = None
        columns: Dict[int, Optional[str]] = {}
        # "begun": no row of figures yet; "ended": by an empty row or a title, what follows is of no heading; None: under another heading
        state: Optional[str] = None
        spaced = empty = False  # an empty row under the heading and between all rows: so the table is written, it ends nothing
        groups = False  # titles between the rows ("Electrical", "Mechanical"), the first of them right under the heading
        for row in rows:
            heads = {i: match["unit"] for i, cell in enumerate(row) if (match := _COLUMN.fullmatch(cell)) and cell.strip()}
            if heads:
                header, columns, state, groups, spaced, empty = row, heads, "begun", False, False, False
                continue
            if state is None:
                continue
            as_text = " | ".join(" ".join(cell.split()) for cell in row if cell.strip())
            if not as_text:
                spaced, empty = spaced or state == "begun", True
                state = state if state == "begun" or spaced else "ended"
                continue
            spaced, empty = spaced and empty, False
            if re.fullmatch(r"[\s|:=-]*", as_text):  # the line that some draw under a heading
                continue
            if self._is_another_heading(header, columns, row):
                state = None
                continue
            if state == "ended":
                if any(re.search(r"\d", row[i]) for i in columns if i < len(row)):
                    out.not_placed.append(as_text)
                continue
            if len(row) != len(header):
                if TIME.search(as_text):
                    out.not_placed.append(as_text)
                else:
                    state = "ended"
                continue
            if self._is_a_title(row, columns):
                under = {i: match["unit"] for i in columns if (match := _COLUMN.fullmatch(f"lead time {row[i]}"))}
                if state == "begun" and any(row[i].strip() for i in columns) and len(under) == len(columns):  # a second line of the heading: "(weeks)"
                    columns = {i: under[i] or unit for i, unit in columns.items()}
                    continue
                groups = groups or state == "begun"
                if not groups or _OTHER_TIMES.search(as_text) or not self._in_one_cell(row):
                    state = "ended"
                    if any(re.search(r"\d", row[i]) for i in columns):
                        out.not_placed.append(as_text)
                continue
            state = "rows"
            said = [(row[i], self._in_cell(row[i], unit)) for i, unit in columns.items() if row[i].strip()]
            if not said:
                continue
            times = {days_of(time) if time else None for _, time in said}
            name = self._named_in_row(header, row, columns)
            if len(times) != 1 or None in times or not name:
                if any(re.search(r"\d", cell) for cell, _ in said):
                    out.not_placed.append(as_text)
                continue
            for equipment in self._equipment(name):
                out.read.append((equipment, days_of(said[0][1]), said[0][1], as_text))

    def _is_another_heading(self, header: List[str], columns: Dict[int, Optional[str]], row: List[str]) -> bool:
        """The heading of another table: it repeats a word of this one's in its place, or names another time where the lead times stood."""
        plain = [" ".join(cell.split()).lower() for cell in row]
        said = [plain[i] for i in columns if i < len(row) and plain[i]]
        if self._in_one_cell(plain) or any(self._in_cell(cell, "days") for cell in said) or any(map(self._named, row)):
            return False
        return (any(i not in columns and cell and i < len(header) and cell == " ".join(header[i].split()).lower() for i, cell in enumerate(plain))
                or any(_OTHER_TIMES.search(cell) and not re.search(r"\d", cell) and not _ANSWER.match(cell) for cell in said))

    @staticmethod
    def _in_one_cell(row: List[str]) -> bool:
        return len(set(row) - {""}) == 1

    def _is_a_title(self, row: List[str], columns: Dict[int, Optional[str]]) -> bool:
        """A row of words alone that belongs to no equipment: a title, or a heading in words nobody knows."""
        if not any(re.search(r"[^\W\d_]", cell) for cell in row):
            return False
        if self._in_one_cell(row) and _OTHER_TIMES.search("".join(set(row))) and not TIME.search("".join(set(row))):
            return True
        said = [row[i] for i in columns if row[i].strip()]
        if any(_OTHER_TIMES.match(cell.strip()) and not _ANSWER.match(cell) for cell in said):
            return True
        if any(self._named(cell) for i, cell in enumerate(row) if i not in columns):
            return False
        if not said:
            return self._in_one_cell(row)
        return not any(re.search(r"\d", cell) or _ANSWER.match(cell) for cell in said)

    @staticmethod
    def _in_cell(cell: str, unit: Optional[str]) -> Optional[str]:
        cell = " ".join(cell.split())
        bare = _BARE_NUMBER.fullmatch(cell)
        if bare:
            return f"{bare['number']} {unit}" if unit else None
        said = re.match(rf"{_LINK}*\s*(?P<time>{_T})", cell, re.I)
        if not said or not _WHOLE.match(cell, said.end()):
            return None
        others = {days_of(m.group(0)) for m in TIME.finditer(re.sub(r"\([^()]*\)", "", cell[said.end():]))}
        return said["time"] if others <= {days_of(said["time"])} else None

    def _named(self, cell: str) -> Optional[str]:
        """The equipment a cell names, when it is the equipment itself and not a piece of it or work on it."""
        cell = " ".join(cell.split())
        said = self.subject.match(cell)
        if not said or TIME.search(cell) or _PIECE.search(cell[said.end():]) or self._others(cell[said.end():], said["names"]):
            return None
        return said["names"]

    def _named_in_row(self, header: List[str], row: List[str], columns: Dict[int, Optional[str]]) -> Optional[str]:
        others = [i for i in range(len(row)) if i not in columns and row[i].strip()]
        named = [(i, name) for i in others if (name := self._named(row[i]))]
        if len({tuple(self._equipment(name)) for _, name in named}) != 1:
            return None
        for i in others:
            if i not in (n for n, _ in named) and (_PIECE_COLUMN.search(header[i]) or (_PIECE.search(row[i]) and not _REMARKS.search(header[i]))):
                return None
        return named[0][1]


#: After "20 weeks lead time": the words are the whole of it, not "20 weeks lead time items".
_WHOLE_COMPOUND = re.compile(rf"(?=\s*(?:$|[^\w\s-]|[-–—](?!\w)|{_FUNCTION}|is\b|{_FROM}|(?:upon|on|ex|once|subject)\b))", re.I)
