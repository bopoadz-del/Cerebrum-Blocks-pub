#!/usr/bin/env python3
"""The documents and RFIs of a Procore project, read only, as a part of another product.

The whole code is in ``kprocore/`` beside this file and needs nothing but Python. The account is set by PROCORE_BASE_URL
(https), PROCORE_TOKEN and PROCORE_COMPANY_ID, the company's id that Procore asks for with each call. Without the first two
every call is refused and nothing is asked.

    run(action="list_documents", project_id="44")["documents"]     # every page
    run(action="get_document", project_id="44", document_id="9")["document"]["revision"]
    run(action="list_mail", project_id="44")["mail"]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kprocore import NEEDS, ProcoreReader

__all__ = ["NEEDS", "ProcoreReader", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``action``, ``project_id`` and ``document_id``, by name or as a record under ``input``. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    given = kwargs.pop("input", None)
    if isinstance(given, str):
        try:
            given = json.loads(given)
        except ValueError:
            pass
    if given is not None and not isinstance(given, dict):
        return {"status": "error", "error": f"input must be an object, not {type(given).__name__}; give {{'action': ..., 'project_id': ...}}"}
    return ProcoreReader().ask(given, kwargs)
