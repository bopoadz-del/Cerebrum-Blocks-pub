"""Word-level lexical retrieval shared by the vector blocks.

A retrieval block that has no embedding model (an air-gapped or
``--network none`` deployment, CI) still has to find the document a
natural-language question is about. Hashing the text into a vector does not
do that: two wordings of the same question share no hash. This module is the
offline path:

* ``tokenize`` -- lower-cases, splits on anything that is not a letter or a
  digit, drops a standard English stop-word list and reduces each word with
  the Porter stemmer, so "roasting", "roasted" and "roasts" are one term.
* ``LexicalIndex`` -- Okapi BM25 over the indexed texts. Every hit carries its
  raw BM25 score, a normalised score and its *coverage*: the share of the
  query's inverse-document-frequency weight that the document matches. A
  query word the collection never uses carries the largest idf weight, so a
  question about something the collection does not hold has low coverage
  against every document; ``search`` drops hits below ``min_coverage``.
* ``reciprocal_rank_fusion`` -- combines the lexical ranking with a semantic
  (embedding) ranking when a model is loaded.

Nothing here knows any domain: the term statistics come only from the texts
the caller indexed.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

#: Okapi BM25 defaults (Robertson & Zaragoza, "The Probabilistic Relevance
#: Framework: BM25 and Beyond", 2009).
BM25_K1 = 1.5
BM25_B = 0.75

#: Reciprocal rank fusion constant (Cormack, Clarke & Buettcher, SIGIR 2009).
RRF_K = 60

#: Default lexical relevance floor: a hit must match at least this share of
#: the query's idf weight. Declared as an overridable input by the blocks.
DEFAULT_MIN_COVERAGE = 0.35

#: The Snowball project's English stop-word list (function words only).
STOP_WORDS = frozenset("""
i me my myself we our ours ourselves you your yours yourself yourselves he him
his himself she her hers herself it its itself they them their theirs
themselves what which who whom this that these those am is are was were be
been being have has had having do does did doing would should could ought
i'm you're he's she's it's we're they're i've you've we've they've i'd you'd
he'd she'd we'd they'd i'll you'll he'll she'll we'll they'll isn't aren't
wasn't weren't hasn't haven't hadn't doesn't don't didn't won't wouldn't
shan't shouldn't can't cannot couldn't mustn't let's that's who's what's
here's there's when's where's why's how's a an the and but if or because as
until while of at by for with about against between into through during
before after above below to from up down in out on off over under again
further then once here there when where why how all any both each few more
most other some such no nor not only own same so than too very can will just
s t d ll m o re ve y
""".split())

_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)?", re.UNICODE)


# -- Porter stemmer ----------------------------------------------------------
#
# M. F. Porter, "An algorithm for suffix stripping", Program 14(3), 1980.
# The original algorithm, steps 1a-5b, written out so the offline path needs
# no third-party stemming package.

_VOWELS = frozenset("aeiou")


def _is_consonant(word: str, i: int) -> bool:
    ch = word[i]
    if ch in _VOWELS:
        return False
    if ch == "y":
        return i == 0 or not _is_consonant(word, i - 1)
    return True


def _measure(stem: str) -> int:
    """m in [C](VC)^m[V]."""
    m = 0
    i, n = 0, len(stem)
    while i < n and _is_consonant(stem, i):
        i += 1
    while i < n:
        while i < n and not _is_consonant(stem, i):
            i += 1
        if i >= n:
            break
        while i < n and _is_consonant(stem, i):
            i += 1
        m += 1
    return m


def _has_vowel(stem: str) -> bool:
    return any(not _is_consonant(stem, i) for i in range(len(stem)))


def _ends_double_consonant(word: str) -> bool:
    return (len(word) >= 2 and word[-1] == word[-2]
            and _is_consonant(word, len(word) - 1))


def _cvc(word: str) -> bool:
    """consonant-vowel-consonant ending, the last not w, x or y."""
    if len(word) < 3:
        return False
    return (_is_consonant(word, len(word) - 3)
            and not _is_consonant(word, len(word) - 2)
            and _is_consonant(word, len(word) - 1)
            and word[-1] not in "wxy")


def _replace(word: str, suffix: str, repl: str, min_m: int) -> Optional[str]:
    """``word`` with ``suffix`` replaced when the stem's measure > min_m;
    None when the suffix does not match (so the caller tries the next rule)."""
    if not word.endswith(suffix):
        return None
    stem = word[: len(word) - len(suffix)]
    return stem + repl if _measure(stem) > min_m else word


_STEP2 = (
    ("ational", "ate"), ("tional", "tion"), ("enci", "ence"), ("anci", "ance"),
    ("izer", "ize"), ("abli", "able"), ("alli", "al"), ("entli", "ent"),
    ("eli", "e"), ("ousli", "ous"), ("ization", "ize"), ("ation", "ate"),
    ("ator", "ate"), ("alism", "al"), ("iveness", "ive"), ("fulness", "ful"),
    ("ousness", "ous"), ("aliti", "al"), ("iviti", "ive"), ("biliti", "ble"),
)
_STEP3 = (
    ("icate", "ic"), ("ative", ""), ("alize", "al"), ("iciti", "ic"),
    ("ical", "ic"), ("ful", ""), ("ness", ""),
)
_STEP4 = (
    "al", "ance", "ence", "er", "ic", "able", "ible", "ant", "ement", "ment",
    "ent", "ion", "ou", "ism", "ate", "iti", "ous", "ive", "ize",
)


def porter_stem(word: str) -> str:
    """The Porter stem of a lower-case word."""
    if len(word) <= 2:
        return word
    # Step 1a
    if word.endswith("sses"):
        word = word[:-2]
    elif word.endswith("ies"):
        word = word[:-2]
    elif word.endswith("ss"):
        pass
    elif word.endswith("s"):
        word = word[:-1]
    # Step 1b
    step1b_extra = False
    if word.endswith("eed"):
        if _measure(word[:-3]) > 0:
            word = word[:-1]
    elif word.endswith("ed") and _has_vowel(word[:-2]):
        word = word[:-2]
        step1b_extra = True
    elif word.endswith("ing") and _has_vowel(word[:-3]):
        word = word[:-3]
        step1b_extra = True
    if step1b_extra:
        if word.endswith(("at", "bl", "iz")):
            word += "e"
        elif _ends_double_consonant(word) and word[-1] not in "lsz":
            word = word[:-1]
        elif _measure(word) == 1 and _cvc(word):
            word += "e"
    # Step 1c
    if word.endswith("y") and _has_vowel(word[:-1]):
        word = word[:-1] + "i"
    # Step 2
    for suffix, repl in _STEP2:
        out = _replace(word, suffix, repl, 0)
        if out is not None:
            word = out
            break
    # Step 3
    for suffix, repl in _STEP3:
        out = _replace(word, suffix, repl, 0)
        if out is not None:
            word = out
            break
    # Step 4
    for suffix in _STEP4:
        if word.endswith(suffix):
            stem = word[: len(word) - len(suffix)]
            if suffix == "ion" and not stem.endswith(("s", "t")):
                break
            if _measure(stem) > 1:
                word = stem
            break
    # Step 5a
    if word.endswith("e"):
        stem = word[:-1]
        m = _measure(stem)
        if m > 1 or (m == 1 and not _cvc(stem)):
            word = stem
    # Step 5b
    if _measure(word) > 1 and _ends_double_consonant(word) and word.endswith("l"):
        word = word[:-1]
    return word


def tokenize(text: str) -> List[str]:
    """Content terms of ``text``: lower-cased words, stop words dropped,
    Porter-stemmed. Numbers are kept as they are."""
    if not isinstance(text, str):
        return []
    out = []
    for raw in _TOKEN.findall(text.lower()):
        if raw in STOP_WORDS:
            continue
        word = raw.replace("'", "")
        if word in STOP_WORDS:
            continue
        if word.isdigit():
            out.append(word)
        elif len(word) > 1:
            out.append(porter_stem(word) if word.isascii() else word)
    return out


# -- BM25 --------------------------------------------------------------------


class LexicalIndex:
    """Okapi BM25 over a fixed list of texts (positions 0..n-1)."""

    kind = "lexical_bm25"

    def __init__(self, texts: Sequence[Optional[str]], k1: float = BM25_K1, b: float = BM25_B):
        self.k1 = float(k1)
        self.b = float(b)
        self._tf: List[Counter] = [Counter(tokenize(t or "")) for t in texts]
        self._len = [sum(tf.values()) for tf in self._tf]
        self.size = len(self._tf)
        indexed = [n for n in self._len if n]
        self.avgdl = (sum(indexed) / len(indexed)) if indexed else 0.0
        self._df: Counter = Counter()
        for tf in self._tf:
            self._df.update(tf.keys())

    def idf(self, term: str) -> float:
        """BM25 idf (the non-negative Lucene form); a term no document uses
        gets the largest value the collection allows."""
        n = self._df.get(term, 0)
        return math.log(1.0 + (self.size - n + 0.5) / (n + 0.5))

    def score(self, query: str) -> Tuple[List[str], List[Dict[str, float]]]:
        """(query terms, one record per document that matches a query term).

        Each record: ``index``, ``bm25``, ``score`` (BM25 divided by the
        query's total idf weight -- 1.0 for an average-length document that
        holds every query term once -- capped at 1.0), ``coverage`` (the
        share of the query's idf weight the document matches, 0..1) and
        ``matched`` (the matched terms).
        """
        terms = list(dict.fromkeys(tokenize(query)))
        if not terms or not self.size or not self.avgdl:
            return terms, []
        weights = {t: self.idf(t) for t in terms}
        total = sum(weights.values()) or 1.0
        hits = []
        for i, tf in enumerate(self._tf):
            dl = self._len[i]
            if not dl:
                continue
            bm25 = 0.0
            matched_weight = 0.0
            matched = []
            norm = self.k1 * (1.0 - self.b + self.b * dl / self.avgdl)
            for t in terms:
                f = tf.get(t, 0)
                if not f:
                    continue
                bm25 += weights[t] * f * (self.k1 + 1.0) / (f + norm)
                matched_weight += weights[t]
                matched.append(t)
            if not matched:
                continue
            hits.append({
                "index": i,
                "bm25": bm25,
                "score": min(1.0, bm25 / total),
                "coverage": matched_weight / total,
                "matched": matched,
            })
        hits.sort(key=lambda h: (-h["bm25"], h["index"]))
        return terms, hits

    def search(self, query: str, min_coverage: float = DEFAULT_MIN_COVERAGE
               ) -> Tuple[List[Dict[str, float]], Optional[str]]:
        """(ranked hits at or above the floor, why-empty reason or None)."""
        terms, hits = self.score(query)
        if not self.size or not self.avgdl:
            return [], "the collection holds no indexed text"
        if not terms:
            return [], "the query has no searchable terms (only stop words or punctuation)"
        if not hits:
            return [], "no indexed document contains any of the query's terms"
        kept = [h for h in hits if h["coverage"] >= min_coverage]
        if not kept:
            best = max(h["coverage"] for h in hits)
            return [], (f"no document matches enough of the query: the best covers "
                        f"{best:.2f} of the query's term weight, below min_coverage "
                        f"{min_coverage:.2f}")
        return kept, None


def reciprocal_rank_fusion(rankings: Iterable[Sequence], k: int = RRF_K) -> Dict:
    """``{key: fused score}`` from ranked key lists (best first). Each list
    adds 1 / (k + rank) for the keys it holds; scores are divided by the
    best possible total so they read 0..1."""
    lists = [list(r) for r in rankings]
    fused: Dict = {}
    for ranking in lists:
        for rank, key in enumerate(ranking, start=1):
            fused[key] = fused.get(key, 0.0) + 1.0 / (k + rank)
    best = len(lists) / (k + 1.0) if lists else 1.0
    return {key: value / best for key, value in fused.items()}


def valid_fraction(value, label: str) -> Tuple[Optional[float], Optional[str]]:
    """(value, None) for a number in [0, 1], else (None, refusal)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        return None, f"{label} must be a number between 0 and 1"
    return float(value), None
