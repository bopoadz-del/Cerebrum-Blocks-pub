#!/usr/bin/env python3
"""What a specification asks for and what it rules out, as a part of another product.

The whole code is in ``kspecread/`` beside this file. A text needs nothing but Python; a PDF needs pymupdf.

    out = run(input="f'c = 30 MPa. Steel shall not be Grade 40. Concrete shall conform to ACI 318.")
    out["grade_requirements"][0]["value"], out["grade_requirements"][0]["unit"]    # "30", "MPa"
    [e["value"] for e in out["excluded"]]                                          # ["40"]
    out["not_read"]                                                                # what a person has to look at
    run(file_path="spec.pdf", max_pages=300)["pages_without_text"]                 # pages that are scans
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kspecread import analyse, gather, lookup_grade, lookup_standard, read_spec

__all__ = ["analyse", "lookup_grade", "lookup_standard", "read_spec", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` is the text, or a record with ``text`` or ``file_path``; ``max_pages`` is for a PDF. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    given, refusal = gather(kwargs.pop("input", None), kwargs)
    return refusal or analyse(given.get("file_path"), given.get("text"), given.get("max_pages", 100))
