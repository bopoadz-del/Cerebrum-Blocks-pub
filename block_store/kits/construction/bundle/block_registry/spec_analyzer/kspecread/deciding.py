"""The words of a sentence that bear on what its figures mean: "not", "no more than", "prohibited", "maximum", "per m3".

They are listed as they are written and in their order. Nothing is said of which figure a word belongs to or which way it
turns it: that is for whoever reads the sentence. A word that is missing here is still in the sentence. Standard library only.
"""

from __future__ import annotations

import re

_MORE = r"(?:more|greater|larger|bigger|higher|longer|later|wider|thicker|deeper|heavier|taller|older|farther|further|stronger|better)"
_LESS = r"(?:less|fewer|smaller|lower|shorter|earlier|sooner|narrower|thinner|shallower|lighter|younger|nearer|closer|weaker|worse|lesser)"
_NOT = r"(?:not|never|no)\s+"
_THAN = rf"(?:{_MORE}|{_LESS})\s+than\b"
_WORDS = re.compile(
    rf"\b(?:{_NOT})?(?:{_MORE}|{_LESS})\s+than\b|\b(?:and|or)\s+(?:{_MORE}|{_LESS}|over|above|under|below|equivalent|equal|similar)\b"
    rf"|\bat\s+(?:the\s+)?(?:very\s+)?(?:least|most|minimum|maximum)\b|\bat\s+a\s+(?:minimum|maximum)\b|\b(?:{_NOT}(?:to\s+)?)?exceed(?:s|ing|ed)?\b|\bin\s+excess\s+of\b"
    r"|\bup\s+to\b|\b(?:min(?:imum)?|max(?:imum)?)\b\.?|\b(?:limit(?:ed|s)?|restrict(?:ed|s)?|capped|cap)\b(?:\s+(?:to|at))?|\bno\s+case\b"
    r"|\b(?:within|between|over|above|below|under|beneath|beyond|outside|inside)\b|[<>\u2264\u2265\u2a7d\u2a7e\u2248~\u00b1]=?|\+/-"
    r"|\b(?:about|approximately|approx|circa|around|roughly|nominal(?:ly)?|average|mean|typical(?:ly)?|estimated?|provisional|tentative|target)\b"
    rf"|\b(?:shall|must|should|may(?!\s+\d)|might|will|would|can|could)\b(?:\s+(?:not|never)\b(?!\s+{_THAN}))?|\b(?:is|are|was|were|do|does|did|has|have|be)\s+(?:not|never)\b(?!\s+{_THAN})|\bcannot\b"
    r"|\b[a-z]+n['\u2019]t\b|\b(?:not|never|none|nor|neither|nothing|nobody|without)\b|\bno\b(?!\.)"
    r"|\b(?:prohibit|forbid|forbad|forbidden|ban|bar(?=red)|disallow|reject|refus|exclud|omit|delet|withdr[ae]w|supersed|obsolet|replac|cancel|void|waiv|revok|"
    r"rescind|suspend|terminat|discontinu|avoid|refrain|preclud|prevent|den(?:y|ied)|unacceptab|unsuitab|unless|except|excep?ting|reserv)\w*"
    r"|\b(?:instead\s+of|in\s+lieu\s+of|rather\s+than|other\s+than|apart\s+from|save\s+for|in\s+place\s+of|subject\s+to|provided\s+that|only|solely)\b"
    r"|\b(?:requir|permit|permiss|allow|accept|approv|optional|recommend|prefer|mandator|oblig|entitl|propos|assum|exempt)\w*"
    r"|\b(?:if|where|when|whenever|until|till|before|after|prior\s+to|following|during|while|otherwise|alternativ(?:e|ely)|either|or|and/or)\b"
    r"|\b(?:original(?:ly)?|revised|previous(?:ly)?|former(?:ly)?|existing|increased?|reduced?|raised|decreased?|adjusted|amended|additional|extra|less|plus|minus|net|"
    r"gross|total|sub-?total|lump\s+sum|balance|including|inclusive|exclusive|excl\b|incl\b|example|e\.g|i\.e|sample|say)\b"
    r"|\b(?:per|each|every)\s+(?!(?:cent|and|or|of|the)\b)(?:(?:square|cubic|linear|running|calendar|working)\s+)?[A-Za-z][\w\u00b2\u00b3]*|\b(?:each|every)\b|\bper\b(?!\s+cent)|(?<=\d)/[A-Za-z][\w\u00b2\u00b3]*", re.IGNORECASE)
_NOTHING = re.compile(
    r"\b(?:not|never|no|none|nor|neither|cannot|without|prohibit\w*|forbid\w*|except|unless|exclud\w*|withdrawn|superseded|shall|must|less|more|than|used?|using)\b", re.IGNORECASE)


def words_that_decide(text: str) -> list[str]:
    """Each such word or phrase once, as written, in the order of the text."""
    found: dict[str, str] = {}
    for m in _WORDS.finditer(text):
        said = re.sub(r"\s+", " ", m.group(0)).strip().lstrip("/").rstrip(".")
        if m.group(0).startswith("/"):
            said = f"per {said}"
        if said:
            found.setdefault(said.lower(), said)
    return list(found.values())


def decides(line: str) -> bool:
    """Whether a line holds a word that a sentence cannot lose."""
    return bool(_NOTHING.search(line))
