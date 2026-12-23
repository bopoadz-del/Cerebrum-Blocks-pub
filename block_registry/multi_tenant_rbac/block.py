"""Who may do what, for each customer of a product: customers, members, roles, permissions and resources in a database.

The whole code is in ``tenant_access_core/`` beside this file. A product keeps its own sign-in and hands this block the
signed-in person's id; ``asked_by`` must never be read from what a request says of itself.

    access = Access(DATABASE_URL)  # or the product's own SQLAlchemy engine; the tables are made
    access.create_customer("c1", owner="7", permissions=["invoice.read", "invoice.approve"])
    access.set_role("c1", "clerk", ["invoice.read"], asked_by="7")
    access.add_member("c1", "8", "clerk", asked_by="7")
    if not access.check("c1", "8", "invoice.approve"):  # a yes or no with .reason; a fourth argument names a resource
        ...  # refuse; a change that is not allowed raises Refused, with .code 400, 403, 404 or 409
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from tenant_access_core import (
    ACTIONS,
    WHOLE_CUSTOMER,
    Access,
    Decision,
    Refused,
    answer,
    metadata,
)

__all__ = ["ACTIONS", "WHOLE_CUSTOMER", "Access", "Decision", "Refused", "answer", "metadata", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call without a product around it: ``database_url``, ``action`` and the action's own fields.

    What a request sent goes in ``input``; who asks goes beside it, from the product's own sign-in:
    ``run(input=body, action="change_member", tenant_id=customer, asked_by=person, database_url=url)``."""
    given = kwargs.pop("input", None)
    return answer(None, None, {} if given is None else given, kwargs)
