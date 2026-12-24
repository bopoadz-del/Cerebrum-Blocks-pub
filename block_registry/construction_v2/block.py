#!/usr/bin/env python3
"""The facts of a construction text, each with the sentence it stands in, as a part of another product.

The whole code is in ``ksitetext/`` beside this file and needs nothing but Python.

    out = run(input="Do not place more than 50 m3 of concrete per day.")
    fact = out["facts"][0]
    fact["value"], fact["unit"], fact["sentence"]       # 50, "m3", the whole sentence
    fact["words_that_decide"], fact["meaning"]          # ["Do not", "more than", "per day"], "for the reader of the sentence"
    out["not_read"]                                     # what can be read in more than one way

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

from ksitetext import KINDS, analyse, ask, read_facts

__all__ = ["KINDS", "analyse", "read_facts", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` is the text, or a record with ``text``; the rest are the settings on the card. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    return ask(kwargs.pop("input", None), kwargs)
