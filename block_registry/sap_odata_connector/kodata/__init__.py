"""Reading from SAP, or any other service that speaks OData version 2 or 4. It uses only the standard library, and httpx when
it is given no HTTP client."""

from .actions import ACTIONS, act, gather
from .client import Answer, OData
from .errors import NotSetUp, ODataError, Refused, ServiceError
from .sap import SETTINGS, Sap

__all__ = ["ACTIONS", "SETTINGS", "Answer", "NotSetUp", "OData", "ODataError", "Refused", "Sap", "ServiceError", "act", "gather"]
