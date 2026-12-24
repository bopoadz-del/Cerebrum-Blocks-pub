#!/usr/bin/env python3
"""The facts of a specification, each with the sentence it stands in, as a part of another product.

The whole code is in ``kspecread/`` beside this file. A text needs nothing but Python; a PDF needs pymupdf.

    out = run(input="Grade 40 bars are not to be used. Cover shall be 50 mm.")
    fact = out["facts"][0]
    fact["value"], fact["sentence"], fact["words_that_decide"]     # "40", "Grade 40 bars are not to be used.", ["are not"]
    out["not_read"]                                                # what can be read in more than one way
    run(file_path="spec.pdf", max_pages=300)                 # a file, from the product's own code only

The block does not say what a sentence means: your language model is given the list, says it and quotes the sentence, or a
person reads the list.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kspecread import analyse, gather, lookup_grade, lookup_standard, read_facts, read_spec

__all__ = ["analyse", "lookup_grade", "lookup_standard", "read_facts", "read_spec", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` is the text, or a record with ``text``; ``file_path`` stands beside it (in it a path is refused, for a
    request could name any file here) and ``max_pages`` goes with it. What stands beside ``input`` is the product's word: where a request's input
    says otherwise the call is refused."""
    given, refusal = gather(kwargs.pop("input", None), kwargs)
    return refusal or analyse(given.get("file_path"), given.get("text"), given.get("max_pages", 100))
