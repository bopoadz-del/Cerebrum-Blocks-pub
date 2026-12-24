"""The words of a text in its own language, and passages in order of the words they share with a question.

A search by vectors misses what has no meaning of its own: clause 8.4.2, part number MAT-0117, a name. This search looks at
the words alone, in any language and script. It takes no word for more than it is: a passage comes up because it holds a word
of the question, and the answer names the words it holds. Whether that answers the question is for the reader or the model.

* Letters: one form of each (capitals, accents, Arabic vowel signs and alef forms, digits of any script).
* Codes: ``8.4.2``, ``IPS-600``, ``C30/37`` are one word and also found by their parts, but asked for whole they count whole.
* Forms of a word (curing, cured): by the stemmer of the text's language, where it is stated or its small words show it.
* Scripts that set no space between words (Chinese, Japanese, Thai): two letters at a time.
* The small words of a language (the, of, is) stand in any text and find nothing; ``function_words.json`` holds them.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

try:
    import snowballstemmer
except ImportError:  # words are then matched as they are written
    snowballstemmer = None

#: The k of the sum of 1/(k + rank), as its authors chose it (Cormack, Clarke and Buettcher, SIGIR 2009).
RANK_K = 60

_MARKS = "".join(chr(c) for c in range(0x0300, 0xFB20) if unicodedata.category(chr(c)).startswith("M"))
_LETTER = f"(?:[^\\W_]|[{re.escape(_MARKS)}])"
_WORD = re.compile(f"{_LETTER}+(?:(?:[-./:_'’&\u2010-\u2015]|(?<=\\d),(?=\\d)){_LETTER}+)*")
_JOINT = re.compile("([-./:_'’&\u2010-\u2015])")
#: Accents, Hebrew points and Arabic vowel signs. The vowel signs of the scripts of India are letters and stay.
_ACCENTS = re.compile("[\u0300-\u036f\u0591-\u05bd\u05bf-\u05c7\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]")
_ONE_LETTER = str.maketrans({"ى": "ي", "ی": "ي", "ة": "ه", "ک": "ك", "ٱ": "ا", "ـ": None, "٫": ".", "٬": ","})
_NO_SPACES = re.compile("([\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\U00020000-\U0003ffff]+)")
#: A script that belongs to one language the stemmer knows, where no word told the language.
_SCRIPTS = {"ARABIC": "arabic", "ARMENIAN": "armenian", "DEVANAGARI": "hindi", "GREEK": "greek", "TAMIL": "tamil"}
#: The most parts of a code that are looked at two and more at a time.
_PARTS = 8


class Asked(NamedTuple):
    """One word of a question."""

    word: str
    forms: Tuple[str, ...]
    code: bool


class Passages(list):
    """Passages in order, and under ``how`` what was searched, by what, and what was not."""

    def __init__(self, rows: Iterable[Any] = (), how: Optional[Dict[str, Any]] = None):
        super().__init__(rows)
        self.how: Dict[str, Any] = how or {}


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return re.sub(r"[^\x00-\x7f]", lambda m: str(unicodedata.digit(m[0])) if m[0].isdigit() else m[0], text)


def _one_form(word: str) -> str:
    return unicodedata.normalize("NFC", _ACCENTS.sub("", unicodedata.normalize("NFD", word))).translate(_ONE_LETTER)


def _has_digit(word: str) -> bool:
    return any(c.isdigit() for c in word)


@lru_cache(maxsize=1)
def _small() -> Dict[str, frozenset]:
    lists = json.loads(Path(__file__).with_name("function_words.json").read_text(encoding="utf-8"))["words"]
    return {language: frozenset(_one_form(_clean(w)) for w in words.split()) for language, words in lists.items()}


def languages_known() -> Tuple[str, ...]:
    return tuple(sorted({*_small(), *(snowballstemmer.algorithms() if snowballstemmer else ())}))


def language_named(name: Any) -> Optional[str]:
    """A language somebody stated, by its English name. One that is not known here is refused: nothing would be matched by it."""
    if name is None or not str(name).strip():
        return None
    said = str(name).strip().lower()
    if said not in languages_known():
        raise ValueError(f"language {str(name)[:40]!r} is not known here; it is one of {', '.join(languages_known())}")
    return said


@lru_cache(maxsize=64)
def _stemmer(language: str) -> Any:
    known = snowballstemmer is not None and language in snowballstemmer.algorithms()
    return snowballstemmer.stemmer(language) if known else None


def _stem(word: str, language: Optional[str]) -> Optional[str]:
    stemmer = _stemmer(language) if language and not _has_digit(word) else None
    return f"~{language}:{_one_form(stemmer.stemWord(word))}" if stemmer else None


def language_of(text: str) -> Optional[str]:
    """The language whose small words stand in the text most often, else the one its script belongs to, else None."""
    words = Counter(_one_form(w) for w in _WORD.findall(_clean(text)))
    counts = Counter({language: sum(n for w, n in words.items() if w in small) for language, small in _small().items()})
    first, second = counts.most_common(2)
    if first[1] > second[1]:
        return first[0]
    scripts = Counter(unicodedata.name(w[0], "?").split()[0] for w in words.elements())
    most = scripts.most_common(1)
    return _SCRIPTS.get(most[0][0]) if most and most[0][1] * 2 > sum(scripts.values()) else None


def _joined(parts: Sequence[str]) -> str:
    """Letters, digits and one kind of joint: every dash is a hyphen."""
    return re.sub("[\u2010-\u2015]", "-", "".join(parts))


def _written(code: str) -> List[str]:
    """A code as it stands and as others write it: A-12 is A12, 1,200 is 1200. 8.4.2 is not 842, nor 12,5 125."""
    plain = re.sub(r",(?=\d{3}(?!\d))", "", code)
    bare = _JOINT.sub("", plain) if any(c.isalpha() for c in plain) else plain
    return list(dict.fromkeys(_one_form(form) for form in (_joined([code]), plain, bare)))


def _pieces(word: str) -> List[str]:
    """Where a script sets no spaces: its letters two at a time; a single one as it is."""
    out: List[str] = []
    for run in _NO_SPACES.split(word):
        if run and _NO_SPACES.fullmatch(run) and len(run) > 1:
            out += [run[i:i + 2] for i in range(len(run) - 1)]
        elif run:
            out.append(run)
    return out


def words_of(text: str, language: Optional[str] = None) -> List[str]:
    """Every form under which the words of a passage are found, in order of the alphabet."""
    out = set()
    for match in _WORD.findall(_clean(text)):
        parts = _JOINT.split(match)
        plain = parts[::2]
        if len(plain) > 1 and _has_digit(match):
            for start in range(0, len(parts), 2) if len(plain) <= _PARTS else ():
                for end in range(start + 3, len(parts) + 1, 2):
                    out.update(_written(_joined(parts[start:end])))
            out.update(_written(_joined(parts)))
        for part in plain:
            unit = re.fullmatch(r"(\d+)([^\W\d_]+)", part)
            for piece in (*_pieces(part), *(unit.groups() if unit else ())):
                out.update(_written(piece))
                if _NO_SPACES.fullmatch(piece):
                    out.update(piece)
                elif stem := _stem(piece, language):
                    out.add(stem)
    return sorted(out - {""})


def asked_words(question: str, languages: Iterable[str] = ()) -> List[Asked]:
    """The words of a question to look for, each with the forms it is found under in texts of these languages. Its small words
    are left out, unless it holds no others."""
    languages = tuple(sorted(set(languages)))
    small = [_small()[name] for name in {*languages, language_of(question)} if name in _small()]
    found: Dict[str, Asked] = {}
    for match in _WORD.findall(_clean(question)):
        parts = _JOINT.split(match)
        if len(parts) > 1 and _has_digit(match):
            forms = _written(_joined(parts))
            label = parts[0].isalpha() and len(parts[0]) > 1 and parts[1] in ".:"  # cl.8.4.2, ref:MAT-01
            if label and _has_digit("".join(parts[2:])):
                forms += _written(_joined(parts[2:]))
            found.setdefault(forms[0], Asked(match, tuple(dict.fromkeys(forms)), True))
            continue
        for piece in (p for part in parts[::2] for p in _pieces(part)):
            word = _one_form(piece)
            stems = () if _NO_SPACES.fullmatch(piece) else (_stem(piece, language) for language in languages)
            if word:
                found.setdefault(word, Asked(piece, tuple(dict.fromkeys(f for f in (*_written(piece), *stems) if f)), _has_digit(word)))
    telling = [asked for word, asked in found.items() if not any(word in words for words in small)]
    return telling or list(found.values())


def weight(passages: int, holding: int) -> float:
    """How much a word tells: the fewer passages hold it, the more (the inverse document frequency of BM25)."""
    return math.log(1 + (passages - holding + 0.5) / (holding + 0.5))


def by_words(asked: Sequence[Asked], passages: Sequence[Tuple[Any, Iterable[str]]]) -> Tuple[List[Tuple[Any, float, List[int]]], List[int]]:
    """(passage, sum of the weights of the words it holds, which words) in order, and how many passages hold each word.
    Of two that hold the same, the shorter one stands first. A passage that holds none is not there."""
    held = []
    for key, words in passages:
        words = set(words)
        if at := [i for i, one in enumerate(asked) if not words.isdisjoint(one.forms)]:
            held.append((key, at, len(words)))
    holding = [sum(i in at for _, at, _ in held) for i in range(len(asked))]
    weights = [weight(len(passages), n) for n in holding]
    ranked = [(key, math.fsum(weights[i] for i in at), at, size) for key, at, size in held]
    ranked.sort(key=lambda r: (-r[1], r[3], str(r[0])))
    return [(key, score, at) for key, score, at, _ in ranked], holding


def join_by_rank(lists: Dict[str, Sequence[Dict[str, Any]]], top_k: int, key: str = "chunk_id") -> List[Dict[str, Any]]:
    """Several searches in one order, by the sum of 1/(k + rank). The first passage of each search is among those given, and so
    is one for each code of the question that stands in a passage: what one search alone knows is not outvoted."""
    joined: Dict[Any, Dict[str, Any]] = {}
    for name, rows in lists.items():
        for rank, row in enumerate(rows, start=1):
            there = joined.setdefault(row[key], {**row, "score": 0.0, "found_by": []})
            there.update({field: value for field, value in row.items() if field not in ("score", "found_by") and there.get(field) is None})
            there["score"] += 1.0 / (RANK_K + rank)
            there["found_by"].append(name)
    order = sorted(joined.values(), key=lambda row: -row["score"])
    first = {id(joined[rows[0][key]]) for rows in lists.values() if rows}
    for code in dict.fromkeys(code for row in order for code in row.get("codes_found") or ()):
        holding = [row for row in order if code in (row.get("codes_found") or ())]
        if not any(id(row) in first for row in holding):
            first.add(id(holding[0]))
    given = {id(row) for row in [r for r in order if id(r) in first][:top_k]}
    for row in order:
        if len(given) >= top_k:
            break
        given.add(id(row))
    out = [row for row in order if id(row) in given]
    for row in out:
        row["score"] = round(row["score"], 6)
        row.pop("codes_found", None)
    return out
