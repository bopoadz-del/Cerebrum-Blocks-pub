"""What the words around a figure or a name say of it: a limit and its direction, or a "not".

    direction("Do not place more than ", " per day")   -> bound "at_most"
    direction("Cover ", " minimum")                    -> bound "at_least"
    stated("Steel shall not be ", " in any slab")      -> "excluded"

Grammar only, for any trade and project. Where the words can be read in two ways the answer says ``unsure`` with the
words themselves, and gives no direction. Standard library only.
"""

from __future__ import annotations

import re
from typing import Any

_FLAGS = re.IGNORECASE

_MORE = (r"(?:more|greater|larger|bigger|higher|longer|later|wider|thicker|deeper|heavier|taller|older|farther|further|"
         r"stronger|better)")
_LESS = (r"(?:less|fewer|smaller|lower|shorter|earlier|sooner|narrower|thinner|shallower|lighter|younger|nearer|closer|"
         r"weaker|worse|lesser)")
#: Verbs that carry a statement of their own; one between a "not" and a figure may start another statement.
_FINITE = frozenset((
    "shall", "must", "should", "may", "might", "will", "would", "can", "could", "is", "are", "was", "were", "has", "have",
    "had", "does", "do", "did", "need", "needs", "ought", "let",
))
_NOT = frozenset(("not", "never", "cannot", "can't", "don't", "doesn't", "didn't", "won't", "shan't", "mustn't", "shouldn't",
                  "isn't", "aren't", "wasn't", "weren't", "needn't", "mayn't"))
_NONE = frozenset(("no", "none", "nor", "neither", "without"))
#: Words after which another part of the sentence starts.
_TURNS = frozenset((
    ",", "and", "but", "then", "while", "whereas", "that", "which", "who", "whose", "if", "unless", "when", "where", "until",
    "till", "before", "after", "because", "since", "so", "however", "provided", "except", "excepting", "than", "(", ")", "–", "—",
))
#: "Nothing until X", "none other than X": what follows one of these is asked for by the "not" before it.
_BUT_FOR = frozenset(("until", "till", "unless", "without", "before", "except", "excepting", "than"))
_TOKEN = re.compile(r"[A-Za-z]+(?:['\u2019][A-Za-z]+)?\.?|\d[\d.,/]*|[,()\u2013\u2014]")
_CLAUSE_END = re.compile(r"[.;:!?](?=\s)|[•|\t]|\n")
#: A currency, or a word that carries a figure, may stand between a limit and its figure.
_TAIL = r"[\s:=()]*(?:(?:of|a|an|the|by|about|sum|amount|total)\b[\s:]*){0,3}(?:(?:[$€£¥]|(?-i:\b[A-Z][A-Za-z]{1,2})\.?)\s*)?$"

_COMPARE = [(re.compile(rf"(?P<w>{p}){_TAIL}", _FLAGS), name) for p, name in (
    (r"\b(?:shall|to|may|must|will)?\s*exceed(?:s|ing|ed)?|\bin\s+excess\s+of", "more_than"),
    (rf"\b{_MORE}\s+than", "more_than"), (rf"\b{_LESS}\s+than", "less_than"),
    (r"\bat\s+(?:the\s+)?(?:very\s+)?least|\bat\s+a\s+minimum(?:\s+of)?|\bnot\s+(?:before|until)|≥|⩾|>=|=>", "at_least"),
    (r"\bat\s+(?:the\s+)?(?:very\s+)?most|\bat\s+a\s+maximum(?:\s+of)?|\bup\s+to(?:\s+and\s+including)?|≤|⩽|<=|=<|\bwithin|"
     r"\b(?:limited|restricted|capped)\s+(?:to|at)", "at_most"),
    (r"\bmin(?:imum|\.)?", "at_least"), (r"\bmax(?:imum|\.)?", "at_most"),
    (r"(?<![<>=])>", "more_than"), (r"(?<![<>=])<", "less_than"),
    (r"\b(?:about|approximately|approx\.?|circa|around|roughly)|~|≈", "about"),
)]
#: "over 30 m" is more than 30 m, or across it; "above 3 m" is more, or higher up. Only a "not" right before settles it.
_LOOSE = re.compile(rf"\b(?P<w>over|above|below|under|beneath){_TAIL}", _FLAGS)
#: "minimum cover: 40 mm", "the maximum size of aggregate shall be 20 mm"
_NAMED_LIMIT = re.compile(
    r"\b(?P<w>min(?:imum|\.)?|max(?:imum|\.)?)\s+(?:(?!(?:min|max|not|no|and|or|but|with|that|which|at|to|from|by|in|on|than|"
    r"is|are|shall|be)\b)[A-Za-z][\w/\-]*(?:\s+|(?=[:=]))){1,6}(?:(?:shall|must|should|will|is|are|be|of|to)\b\s*|[:=]\s*){0,4}$", _FLAGS)
_AFTER = re.compile(
    rf"^\s*[(,]?\s*(?:(?P<w>min(?:imum|\.)?|max(?:imum|\.)?)(?![A-Za-z])|(?P<least>at\s+least|(?:or|and)\s+(?:{_MORE}|over|above|upwards?|up)\b(?!\s+than))|"
    rf"(?P<most>at\s+most|(?:or|and)\s+(?:{_LESS}|under|below|down)\b(?!\s+than)))", _FLAGS)
_TURNED = {"more_than": "at_most", "less_than": "at_least"}
_OTHER_WAY = {"more_than": "less_than", "less_than": "more_than"}
#: "Not earlier than 14 days before the visit" is at most 14 days: counted back from a day, earlier is more.
_COUNTED_BACK = re.compile(r"\s*(?:before|prior\b|ahead\b|in\s+advance)", _FLAGS)
_OF_TIME = re.compile(r"\b(?:earlier|sooner|later)\s+than$", _FLAGS)

#: "Pours of more than 50 m3 are not permitted" is at most 50 m3; "walls more than 3 m high shall not be painted" is no limit.
_NOT_ALLOWED = re.compile(r"^[^.;:,]{0,80}?\b(?:(?:is|are|be)\s+(?:not|never)\s+(?:permitted|allowed|accepted|acceptable)|(?:shall|must|may|will|can)\s*(?:not|never)\s+be\s+"
                          r"(?:permitted|allowed|accepted)|(?:is|are|be)\s+(?:prohibited|forbidden|banned|unacceptable))\b", _FLAGS)
_SAID_NOT = re.compile(r"^[^.;:,]{0,80}?\b(?:(?:shall|must|should|may|will|can|is|are|do|does)\s+(?:not|never)|cannot)\b", _FLAGS)
#: Before one of these a "not" has done its work: "not thicker than 250 mm and at least 95 %".
_PARTS = frozenset((",", "and", "but", "then", "while", "whereas"))

_REFUSED = re.compile(
    r"^(?:\s+[\w/().\-]+){0,7}?\s+(?:(?:shall|must|should|may|will|can|is|are|need|do|does)\s*(?:not|n't|never)|cannot)\s+(?:be\s+)?"
    r"(?:used|permitted|allowed|accepted|acceptable|appl(?:y|ied|icable)|required|needed|necessary|specified|considered|"
    r"suitable|incorporated|adopted|provided|included|supplied|installed|part)\b"
    r"|^(?:\s+[\w/().\-]+){0,7}?\s+(?:(?:is|are|shall\s+be)\s+)?(?:prohibited|forbidden|excluded|banned|unacceptable|not\s+(?:permitted|"
    r"allowed|accepted|acceptable|required|applicable|used))\b", _FLAGS)
_INSTEAD = re.compile(r"\b(?:instead\s+of|in\s+lieu\s+of|rather\s+than|other\s+than|except(?:ing)?(?:\s+for)?|excluding)\s+(?:[\w/\-]+\s+){0,3}$", _FLAGS)


_NOT_WORDS = "|".join(sorted(_NOT | _NONE, key=len, reverse=True)).replace("'", "['\u2019]")
#: Whether a text holds a "not" at all, and whether there is a word or a sign in it.
ANY_NOT = re.compile(rf"\b(?:{_NOT_WORDS})\b", _FLAGS)
_NEAR_NOT = re.compile(rf"\b(?:{_NOT_WORDS})\b(?:\W+\w+){{0,8}}\W*$", _FLAGS)
SAYS = re.compile(r"[^\W\d_]|[<>=~≈≥≤⩾⩽]")


def _since_a_figure(before: str) -> str:
    """The last words, back to the figure before them: a limit stands between its figure and the one before."""
    at = len(before)
    while at and len(before) - at < 160 and not before[at - 1].isdigit():
        at -= 1
    return before[at:]


def _clause(before: str) -> str:
    """The sentence so far, no further back than 400 letters."""
    before = before[-400:]
    ends = list(_CLAUSE_END.finditer(before))
    return before[ends[-1].end():] if ends else before


def negation(before: str) -> tuple[str, str]:
    """("yes", "no" or "unsure": whether a "not" before this place reaches it; the word that leaves it unsure)."""
    if not ANY_NOT.search(before[-400:]):
        return "no", ""
    tokens = [t.replace("\u2019", "'").lower() for t in _TOKEN.findall(_clause(before))]
    finite, turn, found = 0, "", ""
    for at in range(len(tokens) - 1, -1, -1):
        word = tokens[at]
        ahead = tokens[at + 1] if at + 1 < len(tokens) else ""
        behind = tokens[at - 1] if at else ""
        if word in _NOT or word in _NONE:
            if ahead == "only" or (word == "no" and behind[:1].isdigit()):
                continue  # "not only 20 mm"; "12 no 20 mm bars"
            if found or turn:
                return "unsure", turn or found  # two of them, or one in the part of the sentence before this one
            if word == "nor":
                return "yes", ""
            if word == "not":
                reaches = not finite and (ahead in ("", "to", "be", "being") or behind in _FINITE or behind == "to" or at == 0)
            else:
                reaches = finite < (2 if word in _NONE else 1)
            if not reaches:
                return "unsure", word  # "walls not shown are 200 mm thick"
            found = word
        elif word in _FINITE:
            finite += 1
        elif word in _TURNS and not (word == "than" and ahead[:1].isdigit()):  # "not less than 40 mm or more than 60 mm" is one
            if found:
                break
            if finite and not turn:
                return "no", ""  # the part of the sentence with the figure makes a statement of its own
            turn = turn or word
    return ("yes" if found else "no"), ""


def direction(before: str, after: str) -> tuple[dict[str, Any], str, int]:
    """What the words say of a figure that stands between them, the words before it without those, and how many letters
    after it were read for it.

    ``bound``: at_least, at_most, more_than, less_than or about. ``bound_unsure`` with ``bound_words`` when there are such
    words and their direction stays open. ``negated`` when the figure itself is what shall not be ("no 20 mm bars").
    """
    before = before[-400:]
    near = _since_a_figure(before)
    far = len(before) - len(near)
    spoken = bool(SAYS.search(near))
    for pattern, name in _COMPARE if spoken else ():
        m = pattern.search(near)
        if m is None:
            continue
        words = re.sub(r"\s+", " ", m.group("w")).strip()
        rest = before[:far + m.start()]
        if name == "about":
            return {"bound": name}, rest, 0
        if name in _OTHER_WAY and _OF_TIME.search(words) and _COUNTED_BACK.match(after):
            name = _OTHER_WAY[name]
        if words.lower().startswith("not "):
            return {"bound": name}, rest, 0
        said, word = negation(rest)
        if said == "no" and name in _TURNED:
            if _NOT_ALLOWED.search(after):
                return {"bound": _TURNED[name]}, rest, 0
            if _SAID_NOT.search(after):
                return {"bound_unsure": True, "bound_words": words}, rest, 0
        if said == "no" or (said == "unsure" and word in _PARTS and name not in _TURNED):
            return {"bound": name}, rest, 0
        if said == "yes" and name in _TURNED:
            return {"bound": _TURNED[name]}, re.sub(r"\b(?:not|no|nor|never)(?:\s+(?:be|to))*\s*$", "", rest, flags=_FLAGS), 0
        return {"bound_unsure": True, "bound_words": words}, rest, 0
    m = _LOOSE.search(near) if spoken else None
    if m:
        rest, word = before[:far + m.start()], m.group("w").lower()
        more = word in ("over", "above")
        if re.search(r"\b(?:not|no|nor)\s*$", rest, _FLAGS):
            return {"bound": "at_most" if more else "at_least"}, rest, 0
        return {"bound_unsure": True, "bound_words": word}, rest, 0
    m = _NAMED_LIMIT.search(_clause_with_colon(near)) if spoken else None
    if m:
        return {"bound": "at_least" if m.group("w").lower().startswith("min") else "at_most"}, before, 0
    m = _AFTER.match(after)
    if m:
        least = m.group("least") or (m.group("w") or "").lower().startswith("min")
        return {"bound": "at_least" if least else "at_most"}, before, m.end()
    said, _word = negation(before)
    # "No 5" is number 5, or none; and a "not" far before the figure can be about anything in between.
    if said == "yes" and not re.search(r"\bno\.?\s*$", before, _FLAGS) and _NEAR_NOT.search(before[-120:]):
        return {"negated": True}, before, 0
    if said != "no":
        return {"negated_unsure": True}, before, 0
    return {}, before, 0


def _clause_with_colon(before: str) -> str:
    """The sentence so far; "minimum cover: " ends in a colon and is still one."""
    kept = re.search(r"[:=]\s*$", before)
    return _clause(before[:kept.start()]) + kept.group(0) if kept else _clause(before)


def stated(before: str, after: str) -> str:
    """Whether a sentence asks for a thing it names ("named"), says that it shall not be ("excluded"), or leaves it open
    ("unsure"). ``before`` and ``after`` are the sentence on each side of the name."""
    if _REFUSED.search(after[:200]):
        return "excluded"
    said, word = negation(before)
    if said == "yes":
        return "named" if _held_by_a_limit(before) else "excluded"
    if _INSTEAD.search(before[-120:]):
        return "named" if said == "unsure" else "excluded"  # "none other than X" asks for X
    if said == "unsure":
        return "named" if word in _BUT_FOR else "unsure"
    return "named"


def _held_by_a_limit(before: str) -> bool:
    """ "not weaker than C30": the "not" belongs to the limit."""
    return bool(re.search(rf"\b(?:{_MORE}|{_LESS}|below|under|above|over)(?:\s+than)?\s+(?!no\b)(?:[\w\-]+\s+){{0,3}}$", before[-120:], _FLAGS))
