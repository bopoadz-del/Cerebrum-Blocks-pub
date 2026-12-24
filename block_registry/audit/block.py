"""Who did what and when, for each customer of a product: saved in a database, on a chain that shows any later change.

The whole code is in ``audit_trail_core/`` beside this file. The person's id comes from the product's own sign-in.

    trail = Trail(DATABASE_URL, folder="data/audit_waiting", secret=AUDIT_SECRET)  # a URL or the product's own engine
    entry = trail.record("c1", "7", "invoice.approve", resource_type="invoice", resource_id="INV-9", details={"total": "120.50"})
    trail.read("c1", resource_id="INV-9", since="2026-01-01T00:00:00Z")["events"]  # by person, record, action or time
    proof = trail.verify("c1", known={"number": entry["number"], "hash": entry["hash"]})  # known: kept somewhere else
    if not proof["verified"]:
        ...  # proof["violations"] names each entry that was changed, removed, inserted or cut off

An entry without who, what or when raises ``Refused``. One that the database does not take waits in ``folder`` and goes
in with the next; if the file fails too, ``NotSaved`` is raised and the product decides whether its own work goes on.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from audit_trail_core import ACTIONS, NOW, NotSaved, Refused, Trail, answer, metadata

__all__ = ["ACTIONS", "NOW", "NotSaved", "Refused", "Trail", "answer", "metadata", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call without a product around it: ``database_url``, ``action``, ``tenant_id`` and the action's own fields.

    What a request sent goes in ``input``; who did it and for which customer go beside it, from the product's own
    sign-in: ``run(input=body, action="log", tenant_id=customer, principal_id=person, database_url=url)``."""
    given = kwargs.pop("input", None)
    return answer(None, None, {} if given is None else given, kwargs)
