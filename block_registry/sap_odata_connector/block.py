"""Reading from SAP over OData, version 2 or 4: the ledger's accounts, purchase orders, and any other entity set.

The whole code is in ``kodata/`` beside this file. The operator sets SAP_ODATA_BASE_URL and either SAP_ODATA_TOKEN or
SAP_ODATA_USERNAME and SAP_ODATA_PASSWORD, and which service and entity answer the two ready questions
(SAP_GL_ACCOUNTS_SERVICE and _ENTITY, SAP_PO_HEADERS_SERVICE and _ENTITY). Without them it says which is missing.

    sap = Sap()                                                                    # or Sap({"SAP_ODATA_BASE_URL": ...})
    sap.gl_accounts(where={"CompanyCode": "1000"}).rows                            # every page, until none is left
    sap.purchase_orders(where={"CreationDate": {"ge": date(2026, 1, 31)}}, order=["-CreationDate"], top=50)
    sap.read("sap/opu/odata/sap/NAME", "EntitySet", select=["Field"], where={"Amount": {"ge": Decimal("12.50")}}, version="2")

It never writes: GET is the only request it makes. A wrong question raises ``Refused``, a missing setting ``NotSetUp``, and
``ServiceError`` says what the service answered. Rows are never left out in silence. The calls wait for the service.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kodata import (
    ACTIONS,
    Answer,
    NotSetUp,
    OData,
    ODataError,
    Refused,
    Sap,
    ServiceError,
    act,
    gather,
)

__all__ = ["ACTIONS", "Answer", "NotSetUp", "OData", "ODataError", "Refused", "Sap", "ServiceError", "act", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One reading from the SAP the environment names: ``run(action="list_gl_accounts", top=20)``. What a request sent goes in
    ``input``; what stands beside it is the product's word, and where the two differ the call is refused."""
    try:
        action, given = gather(kwargs.pop("input", None), kwargs)
    except Refused as error:
        return {"status": error.status, "reason": str(error)}
    return act(Sap(), action, given)
