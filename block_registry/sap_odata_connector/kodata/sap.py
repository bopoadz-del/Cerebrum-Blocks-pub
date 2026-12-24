"""SAP by its settings, with two ready questions. Which service and entity answer them is a setting: it differs by release."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from .client import Answer, OData
from .errors import NotSetUp, Refused

CONNECTION = ("SAP_ODATA_BASE_URL", "SAP_ODATA_USERNAME", "SAP_ODATA_PASSWORD", "SAP_ODATA_TOKEN", "SAP_ODATA_CLIENT", "SAP_ODATA_VERSION")
READY = ("SAP_GL_ACCOUNTS", "SAP_PO_HEADERS")
SETTINGS = (*CONNECTION, *(f"{ready}_{part}" for ready in READY for part in ("SERVICE", "ENTITY", "VERSION", "SELECT")))


class Sap:
    """``settings`` are the names in ``SETTINGS``; without them, the environment's are used. ``more`` goes to ``OData``."""

    def __init__(self, settings: Mapping[str, str] | None = None, client: Any = None, **more: Any) -> None:
        given = os.environ if settings is None else settings
        self.settings = {name: str(given.get(name) or "").strip() for name in SETTINGS}
        self._client, self._more = client, more
        self._odata: OData | None = None

    def missing(self, ready: str = "") -> list[str]:
        """What has to be set before anything, or before one ready question, can be read."""
        sign_in = [] if self.settings["SAP_ODATA_TOKEN"] else ["SAP_ODATA_USERNAME", "SAP_ODATA_PASSWORD"]
        needed = ["SAP_ODATA_BASE_URL", *sign_in, *([f"{ready}_SERVICE", f"{ready}_ENTITY"] if ready else [])]
        return [name for name in needed if not self.settings[name]]

    def wrong(self, ready: str = "") -> str:
        """Why the settings that are given would be refused, by the very check that a reading makes; "" when they would not,
        or when one is missing. SAP itself is not asked."""
        if self.missing(ready):
            return ""
        try:
            service, entity, question = self._asks(ready) if ready else ("service", "entity", {})
            self._connection().question(service, entity, **question)
        except Refused as error:
            return str(error)
        return ""

    def read(self, service: str, entity: str, **question: Any) -> Answer:
        """Any entity set of any service of this SAP: see ``OData.read`` for select, where, order, top and expand."""
        return self._connection().read(service, entity, **question)

    def _connection(self) -> OData:
        if missing := self.missing():
            raise NotSetUp(missing)
        if self._odata is None:
            s = self.settings
            self._odata = OData(s["SAP_ODATA_BASE_URL"], username=s["SAP_ODATA_USERNAME"], password=s["SAP_ODATA_PASSWORD"],
                                token=s["SAP_ODATA_TOKEN"], version=s["SAP_ODATA_VERSION"], sap_client=s["SAP_ODATA_CLIENT"],
                                client=self._client, **self._more)
        return self._odata

    def gl_accounts(self, **question: Any) -> Answer:
        """The general ledger's accounts, from the service and entity SAP_GL_ACCOUNTS_SERVICE and _ENTITY name."""
        return self._ready("SAP_GL_ACCOUNTS", question)

    def purchase_orders(self, **question: Any) -> Answer:
        """The purchase orders' headers, from the service and entity SAP_PO_HEADERS_SERVICE and _ENTITY name."""
        return self._ready("SAP_PO_HEADERS", question)

    def _ready(self, ready: str, question: dict[str, Any]) -> Answer:
        if missing := self.missing(ready):
            raise NotSetUp(missing)
        service, entity, usual = self._asks(ready)
        question = {name: value for name, value in question.items() if value is not None}
        if usual["select"]:
            _within(ready, usual["select"], question)
            question["select"] = question.get("select") or usual["select"]
        return self.read(service, entity, **{**usual, **question})

    def _asks(self, ready: str) -> tuple[str, str, dict[str, Any]]:
        s = self.settings
        fields = [f.strip() for f in s[f"{ready}_SELECT"].split(",") if f.strip()]
        return s[f"{ready}_SERVICE"], s[f"{ready}_ENTITY"], {"version": s[f"{ready}_VERSION"], "select": fields}


def _within(ready: str, given: list[str], question: Mapping[str, Any]) -> None:
    """Which fields a ready question reads is the operator's to say. A caller may ask for fewer of them, not for others, nor
    for a linked entity that is not named there."""
    for what in ("select", "expand"):
        asked = question.get(what)
        for name in asked if isinstance(asked, (list, tuple)) else ():  # anything else is refused where the question is made
            if isinstance(name, str) and not any(name == field or name.startswith(f"{field}/") for field in given):
                raise Refused(f"{name} is not among the fields that {ready}_SELECT gives: {', '.join(given)}")
