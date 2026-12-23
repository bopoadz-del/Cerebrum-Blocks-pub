"""Evidence of what an action was given and gave back, kept as hashes on the audit block's chain, and a log beside it.

The code is the audit block's, in ``audit_trail_core/``: a product takes both folders, ``audit`` and ``audit_chain``,
and keeps them side by side. The entries of both stand on one chain for each customer, in one database.

    from block import run  # what a request sent goes in input; who and for which customer go beside it

    run(database_url=DATABASE_URL, secret=AUDIT_SECRET, action="record_evidence", tenant_id="c1", principal_id="7",
        input={"action_execution_id": "run-1", "action_type": "journal.post", "payload": {...}, "result": {...}})
    run(database_url=DATABASE_URL, secret=AUDIT_SECRET, action="verify_chain", tenant_id="c1")["violations"]
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
#: Beside this block's folder; or in block_registry/ under it, which is how the Store's image is laid out.
for _audit in (_HERE.parent / "audit", _HERE / "block_registry" / "audit"):
    if (_audit / "audit_trail_core").is_dir():
        if str(_audit) not in sys.path:
            sys.path.insert(0, str(_audit))
        break

try:
    from audit_trail_core import (
        EVIDENCE_ACTIONS,
        NotSaved,
        Refused,
        Trail,
        answer,
        hash_of,
    )
except ModuleNotFoundError as exc:
    if exc.name != "audit_trail_core":
        raise
    raise ModuleNotFoundError(f"audit_chain runs on the audit block's code: put the audit block's folder at {_HERE.parent / 'audit'}",
                              name=exc.name) from exc

__all__ = ["EVIDENCE_ACTIONS", "NotSaved", "Refused", "Trail", "hash_of", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``database_url``, ``action``, ``tenant_id``, ``principal_id`` and the action's own fields."""
    given = kwargs.pop("input", None)
    return answer(None, None, {} if given is None else given, kwargs, EVIDENCE_ACTIONS)
