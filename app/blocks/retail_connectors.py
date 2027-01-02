"""Generic enterprise-integration connector contract + shared adapter helpers.

A domain-neutral interface and a generic adapter that speaks to a configured
REST endpoint. No credentials are hardcoded anywhere in this package: every
secret is read from the environment at call time, and a connector without
its address and key is ``disabled``: its test says so and its pull refuses.
No record is ever made up.

Every connector implements the same async contract:

    connector_id / display_name / capabilities / read_only
    health() / test_connection() / pull() / normalize() / push()
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from app.core.http_errors import error_kind


class ConnectorStatus(str):
    """Closed set of connector statuses (plain str subclass constants).

    Kept as string constants (not an ``enum.Enum``) so connector code can
    return them directly as JSON-safe values without an extra ``.value``.
    """

    DISABLED = "disabled"
    CONFIGURED = "configured"
    CONNECTED = "connected"
    DEGRADED = "degraded"
    ERROR = "error"


ALL_STATUSES = frozenset(
    {
        ConnectorStatus.DISABLED,
        ConnectorStatus.CONFIGURED,
        ConnectorStatus.CONNECTED,
        ConnectorStatus.DEGRADED,
        ConnectorStatus.ERROR,
    }
)


class ConnectorError(RuntimeError):
    """Raised on connector misconfiguration or upstream failure.

    Connector failures always raise ``ConnectorError`` — they never cause a
    handler to fabricate pull/push output. Callers (the API layer) turn this
    into an honest, non-2xx-free response and an audit run record.
    """

    def __init__(self, message: str, *, error_code: str = "connector_error") -> None:
        super().__init__(message)
        self.error_code = error_code


class ConnectorBadge(BaseModel):
    """A short, honest UI badge (e.g. ``Credentials required``, ``Read-only``)."""

    label: str
    tone: str = "neutral"  # neutral | positive | warning | info


class RetailConnector:
    """Base class for every RetailOps enterprise integration connector.

    Subclasses set the class-level metadata attributes and implement the
    five async methods. A connector never makes up a record: without its
    address and key it raises :class:`ConnectorError` with what is missing.
    """

    connector_id: str = "base"
    display_name: str = "Base Connector"
    category: str = "generic"
    vendor_examples: List[str] = []
    capabilities: List[str] = []
    read_only: bool = True
    description: str = ""

    def status(self) -> str:  # pragma: no cover - interface
        raise NotImplementedError

    def badges(self) -> List[ConnectorBadge]:
        """Honest UI badges. Subclasses may override; default is status-derived."""
        status = self.status()
        badges: List[ConnectorBadge] = []
        if status == ConnectorStatus.DISABLED:
            badges.append(ConnectorBadge(label="Not connected", tone="neutral"))
            badges.append(ConnectorBadge(label="Credentials required", tone="warning"))
        elif status == ConnectorStatus.CONFIGURED:
            badges.append(ConnectorBadge(label="Configured", tone="info"))
        elif status == ConnectorStatus.CONNECTED:
            badges.append(ConnectorBadge(label="Connected", tone="positive"))
        elif status == ConnectorStatus.DEGRADED:
            badges.append(ConnectorBadge(label="Degraded", tone="warning"))
        elif status == ConnectorStatus.ERROR:
            badges.append(ConnectorBadge(label="Error", tone="warning"))
        if self.read_only:
            badges.append(ConnectorBadge(label="Read-only", tone="neutral"))
        return badges

    async def health(self) -> Dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError

    async def test_connection(self) -> Dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError

    async def pull(
        self, *, cursor: Optional[str] = None, since: Optional[str] = None
    ) -> Dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError

    async def normalize(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:  # pragma: no cover - interface
        raise NotImplementedError

    async def push(self, operation: str, payload: Dict[str, Any]) -> Dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError

    def public_dict(self) -> Dict[str, Any]:
        """Deterministic, JSON-safe card summary for the ``/v1/integrations`` list."""
        return {
            "connector_id": self.connector_id,
            "display_name": self.display_name,
            "category": self.category,
            "description": self.description,
            "vendor_examples": list(self.vendor_examples),
            "capabilities": list(self.capabilities),
            "read_only": self.read_only,
            "status": self.status(),
            "badges": [b.model_dump() for b in self.badges()],
        }


class GenericRestMixin:
    """The adapter: a minimal, generic authenticated REST GET/POST, used when a base
    URL + API key are configured via environment variables. Without them, or when
    the call fails, it raises :class:`ConnectorError`; nothing stands in for it."""

    base_url: str = ""
    api_key: str = ""

    @staticmethod
    def page(data: Any, asked: Optional[str] = None) -> Dict[str, Any]:
        """One page of the service's answer. An answer without a list of records is not an
        empty list: it is another answer than the one asked for, and is refused. A next page
        that is the page asked for would be asked for ever, and is refused too."""
        records = data.get("records") if isinstance(data, dict) else None
        if not isinstance(records, list):
            got = f"an object with {', '.join(sorted(map(str, data)))[:200] or 'nothing in it'}" if isinstance(data, dict) else type(data).__name__
            raise ConnectorError(f"the service's answer has no list 'records' but is {got}; nothing was pulled", error_code="unknown_answer")
        following = data.get("next_cursor")
        if following is not None and asked is not None and str(following) == str(asked):
            raise ConnectorError(f"the service names the page asked for ({str(asked)[:80]}) as the next one; it would be asked for ever", error_code="unknown_answer")
        return {"records": records, "next_cursor": following, "source": "rest"}

    def not_configured(self, what: str, address: str, key: str) -> ConnectorError:
        return mark_unavailable(ConnectorError(
            f"{what} is not configured: set {address} and {key}. Nothing was pulled, and no record is made up", error_code="not_configured"))

    async def check(self, what: str, address: str, key: str) -> Dict[str, Any]:
        """test_connection: the service's health, or what is missing. ok only when the service answered."""
        if not self.rest_available():
            return {"ok": False, "status": ConnectorStatus.DISABLED, "message": str(self.not_configured(what, address, key))}
        try:
            await self.rest_get_json("health")
            return {"ok": True, "status": ConnectorStatus.CONNECTED, "message": f"{what} endpoint reachable."}
        except ConnectorError as exc:
            return {"ok": False, "status": ConnectorStatus.ERROR, "message": str(exc)}

    def rest_available(self) -> bool:
        return bool(self.base_url and self.api_key)

    def _without_key(self, exc: Exception) -> str:
        """What went wrong, never with the key: some errors quote the header it stands in."""
        key = self.api_key.strip()
        return str(exc).replace(key, "***") if key else str(exc)

    async def rest_get_json(self, path: str, *, params: Optional[Dict[str, Any]] = None) -> Any:
        if not self.rest_available():
            raise mark_unavailable(ConnectorError("generic REST adapter is not configured", error_code="not_configured"))
        import httpx

        url = f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.get(  # a value not given is not sent as an empty one
                    url, params={k: v for k, v in (params or {}).items() if v is not None},
                    headers={"Authorization": f"Bearer {self.api_key}"}
                )
                resp.raise_for_status()
                return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise ConnectorError(f"generic REST request failed: {self._without_key(exc)}", error_code="upstream_error") from None

    async def rest_post_json(self, path: str, *, json_body: Optional[Dict[str, Any]] = None) -> Any:
        if not self.rest_available():
            raise mark_unavailable(ConnectorError("generic REST adapter is not configured", error_code="not_configured"))
        import httpx

        url = f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(
                    url, json=json_body or {}, headers={"Authorization": f"Bearer {self.api_key}"}
                )
                resp.raise_for_status()
                return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise ConnectorError(f"generic REST request failed: {self._without_key(exc)}", error_code="upstream_error") from None

"""POS connector — NCR / Toshiba / D365 Commerce / Generic.

Transactions, sales by SKU, returns, discounts, store/till/timestamp/payment
type, read from the generic REST service at ``RETAILOPS_POS_BASE_URL`` with
``RETAILOPS_POS_API_KEY``. Without them it is disabled and its pull refuses.
"""


import os
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

# base contract symbols are defined above in this same module

VENDORS = ["ncr", "toshiba", "d365_commerce", "generic"]


def _exact(figure: Any) -> Decimal:
    return Decimal(str(figure))


def _figure(rec: Dict[str, Any], name: str, at: int) -> Any:
    """The figure as the record gives it, or None: one it does not give is not zero."""
    value = rec.get(name)
    if value is None:
        return None
    try:
        good = not isinstance(value, bool) and _exact(value).is_finite()
    except InvalidOperation:
        good = False
    if not good:
        raise ConnectorError(f"records[{at}]: {name} is not a number", error_code="bad_record")
    return value


class PosConnector(GenericRestMixin, RetailConnector):
    connector_id = "pos"
    display_name = "POS"
    category = "point_of_sale"
    vendor_examples = ["NCR", "Toshiba", "D365 Commerce", "Generic"]
    capabilities = [
        "transactions", "sales_by_sku", "returns", "discounts",
        "store", "till", "timestamp", "payment_type",
    ]
    read_only = True
    description = (
        "Point-of-sale transaction feed: sales, returns and discounts by SKU, "
        "store and till, with payment type and timestamp."
    )

    def __init__(self) -> None:
        self.vendor = os.getenv("RETAILOPS_POS_VENDOR", "generic").lower()
        self.base_url = os.getenv("RETAILOPS_POS_BASE_URL", "")
        self.api_key = os.getenv("RETAILOPS_POS_API_KEY", "")

    def status(self) -> str:
        return ConnectorStatus.CONFIGURED if self.rest_available() else ConnectorStatus.DISABLED

    def badges(self) -> List[ConnectorBadge]:
        badges = super().badges()
        badges.append(ConnectorBadge(label=f"vendor: {self.vendor}", tone="neutral"))
        return badges

    async def health(self) -> Dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "status": self.status(),
            "vendor": self.vendor,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    async def test_connection(self) -> Dict[str, Any]:
        return await self.check("POS", "RETAILOPS_POS_BASE_URL", "RETAILOPS_POS_API_KEY")

    async def pull(self, *, cursor: Optional[str] = None, since: Optional[str] = None) -> Dict[str, Any]:
        if not self.rest_available():
            raise self.not_configured("POS", "RETAILOPS_POS_BASE_URL", "RETAILOPS_POS_API_KEY")
        data = await self.rest_get_json("transactions", params={"cursor": cursor, "since": since})
        return self.page(data, cursor)

    async def normalize(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        for at, rec in enumerate(records):
            qty, unit_price, discount = (_figure(rec, name, at) for name in ("qty", "unit_price", "discount"))
            # Worked out in decimals and not rounded: how many a currency has is not said here.
            amount = None if qty is None or unit_price is None else float(
                _exact(qty) * _exact(unit_price) - _exact(discount or 0))
            normalized.append(
                {
                    "transaction_id": rec.get("txn_id"),
                    "store": rec.get("store_id"),
                    "till": rec.get("till_id"),
                    "timestamp": rec.get("ts"),
                    "sku": rec.get("sku"),
                    "quantity": qty,
                    "unit_price": unit_price,
                    "discount": discount,
                    "amount": amount,
                    "currency": rec.get("currency"),
                    "payment_type": rec.get("payment_type"),
                    "record_type": rec.get("type", "sale"),
                }
            )
        return normalized

    async def push(self, operation: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        raise ConnectorError(
            "POS connector is read-only in this pilot; push is not supported.",
            error_code="read_only",
        )



"""Inventory & WMS connector — Manhattan / Blue Yonder / RELEX / Generic.

On-hand/available/reserved by warehouse, reorder/safety thresholds,
transfers, receipts and adjustments, read from the generic REST service at
``RETAILOPS_WMS_BASE_URL`` with ``RETAILOPS_WMS_API_KEY``; without them it
is disabled and its pull refuses.

Soft-wired to the existing ``retail.analyse_inventory_risk`` action: the
canonical field names produced by :meth:`normalize` (``sku``, ``on_hand``,
``reorder_point``, ``safety_stock``, ``average_daily_sales``, ``store``) match
``app.retailops.kit.domains.retail.schemas.INVENTORY_ALIASES`` exactly, so a
caller can feed ``to_inventory_risk_rows(normalized)`` straight into that
action's ``rows`` input without any extra mapping.
"""



# base contract symbols are defined above in this same module

VENDORS = ["manhattan", "blue_yonder", "relex", "generic"]


class InventoryWmsConnector(GenericRestMixin, RetailConnector):
    connector_id = "inventory_wms"
    display_name = "Inventory & WMS"
    category = "inventory"
    vendor_examples = ["Manhattan", "Blue Yonder", "RELEX", "Generic"]
    capabilities = [
        "on_hand", "available", "reserved", "warehouse",
        "reorder_point", "safety_stock", "transfers", "receipts", "adjustments",
    ]
    read_only = True
    description = (
        "Warehouse/inventory feed: on-hand, available and reserved stock by "
        "warehouse and SKU, with reorder/safety thresholds and movement events."
    )

    def __init__(self) -> None:
        self.vendor = os.getenv("RETAILOPS_WMS_VENDOR", "generic").lower()
        self.base_url = os.getenv("RETAILOPS_WMS_BASE_URL", "")
        self.api_key = os.getenv("RETAILOPS_WMS_API_KEY", "")

    def status(self) -> str:
        return ConnectorStatus.CONFIGURED if self.rest_available() else ConnectorStatus.DISABLED

    def badges(self) -> List[ConnectorBadge]:
        badges = super().badges()
        badges.append(ConnectorBadge(label=f"vendor: {self.vendor}", tone="neutral"))
        return badges

    async def health(self) -> Dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "status": self.status(),
            "vendor": self.vendor,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    async def test_connection(self) -> Dict[str, Any]:
        return await self.check("WMS", "RETAILOPS_WMS_BASE_URL", "RETAILOPS_WMS_API_KEY")

    async def pull(self, *, cursor: Optional[str] = None, since: Optional[str] = None) -> Dict[str, Any]:
        if not self.rest_available():
            raise self.not_configured("WMS", "RETAILOPS_WMS_BASE_URL", "RETAILOPS_WMS_API_KEY")
        data = await self.rest_get_json("inventory", params={"cursor": cursor, "since": since})
        return self.page(data, cursor)

    async def normalize(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        for rec in records:
            normalized.append(
                {
                    "warehouse": rec.get("warehouse_id"),
                    "store": rec.get("store_id"),
                    "sku": rec.get("sku"),
                    "on_hand": rec.get("on_hand"),
                    "available": rec.get("available"),
                    "reserved": rec.get("reserved"),
                    "reorder_point": rec.get("reorder_point"),
                    "safety_stock": rec.get("safety_stock"),
                    "average_daily_sales": rec.get("average_daily_sales"),
                    "event_type": rec.get("event_type"),
                    "quantity_delta": rec.get("qty_delta"),
                    "timestamp": rec.get("ts"),
                }
            )
        return normalized

    async def push(self, operation: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        raise ConnectorError(
            "Inventory & WMS connector is read-only in this pilot; push is not supported.",
            error_code="read_only",
        )


def to_inventory_risk_rows(normalized_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Map normalized WMS records to ``retail.analyse_inventory_risk`` rows.

    Field names already match ``INVENTORY_ALIASES`` canonical keys, so this is
    a pass-through projection — documented here so the mapping is explicit and
    doesn't silently drift if either schema changes.
    """
    rows: List[Dict[str, Any]] = []
    for rec in normalized_records:
        rows.append(
            {
                "sku": rec.get("sku"),
                "on_hand": rec.get("on_hand"),
                "reorder_point": rec.get("reorder_point"),
                "safety_stock": rec.get("safety_stock"),
                "average_daily_sales": rec.get("average_daily_sales"),
                "store": rec.get("store"),
            }
        )
    return rows



"""Supplier / EDI connector — Ariba / EDI 850/856/810 / Portal.

Purchase orders with promised vs. actual delivery, quantities, short/damaged/
rejected counts, and notices, read from the generic REST service at
``RETAILOPS_EDI_BASE_URL`` with ``RETAILOPS_EDI_API_KEY``; without them it is
disabled and its pull refuses.
"""



# base contract symbols are defined above in this same module

VENDORS = ["ariba", "edi_850", "edi_856", "edi_810", "portal", "generic"]


class SupplierEdiConnector(GenericRestMixin, RetailConnector):
    connector_id = "supplier_edi"
    display_name = "Supplier / EDI"
    category = "supply_chain"
    vendor_examples = ["Ariba", "EDI 850", "EDI 856", "EDI 810", "Portal"]
    capabilities = [
        "orders", "promised_delivery", "actual_delivery", "quantities",
        "short", "damaged", "rejected", "notices",
    ]
    read_only = True
    description = (
        "Supplier order and delivery feed: purchase orders, promised vs. "
        "actual delivery dates, quantities and short/damaged/rejected notices."
    )

    def __init__(self) -> None:
        self.vendor = os.getenv("RETAILOPS_EDI_VENDOR", "generic").lower()
        self.base_url = os.getenv("RETAILOPS_EDI_BASE_URL", "")
        self.api_key = os.getenv("RETAILOPS_EDI_API_KEY", "")

    def status(self) -> str:
        return ConnectorStatus.CONFIGURED if self.rest_available() else ConnectorStatus.DISABLED

    def badges(self) -> List[ConnectorBadge]:
        badges = super().badges()
        badges.append(ConnectorBadge(label=f"vendor: {self.vendor}", tone="neutral"))
        return badges

    async def health(self) -> Dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "status": self.status(),
            "vendor": self.vendor,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    async def test_connection(self) -> Dict[str, Any]:
        return await self.check("Supplier/EDI", "RETAILOPS_EDI_BASE_URL", "RETAILOPS_EDI_API_KEY")

    async def pull(self, *, cursor: Optional[str] = None, since: Optional[str] = None) -> Dict[str, Any]:
        if not self.rest_available():
            raise self.not_configured("Supplier/EDI", "RETAILOPS_EDI_BASE_URL", "RETAILOPS_EDI_API_KEY")
        data = await self.rest_get_json("orders", params={"cursor": cursor, "since": since})
        return self.page(data, cursor)

    async def normalize(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        for rec in records:
            normalized.append(
                {
                    "order_id": rec.get("po_number"),
                    "supplier_id": rec.get("supplier_id"),
                    "sku": rec.get("sku"),
                    "quantity_ordered": rec.get("qty_ordered"),
                    "promised_delivery": rec.get("promised_date"),
                    "actual_delivery": rec.get("actual_date"),
                    "quantity_received": rec.get("qty_received"),
                    "quantity_short": rec.get("qty_short"),
                    "quantity_damaged": rec.get("qty_damaged"),
                    "quantity_rejected": rec.get("qty_rejected"),
                    "notice_type": rec.get("notice_type"),
                    "notice_text": rec.get("notice_text"),
                }
            )
        return normalized

    async def push(self, operation: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        raise ConnectorError(
            "Supplier / EDI connector is read-only in this pilot; push is not supported.",
            error_code="read_only",
        )



"""Power BI connector — CSV/XLSX export of the rows given, and a connectivity test.

The export writes exactly the rows the caller gives (none are made up; with
none it refuses). If ``RETAILOPS_POWERBI_TENANT_ID`` / ``_CLIENT_ID`` /
``_CLIENT_SECRET`` / ``_WORKSPACE_ID`` are all configured,
:meth:`test_connection` performs a real Azure AD client-credentials token
request + a real Power BI REST call to verify workspace access. Nothing is
pulled from Power BI and nothing is published to it here.
"""


import base64
import csv
import io

# base contract symbols are defined above in this same module

_AAD_TOKEN_URL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
_POWERBI_API = "https://api.powerbi.com/v1.0/myorg"
_POWERBI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"


class PowerBiConnector(RetailConnector):
    connector_id = "power_bi"
    display_name = "Power BI"
    category = "analytics_export"
    vendor_examples = ["Microsoft Power BI"]
    capabilities = ["export_csv", "export_xlsx"]
    read_only = False
    description = (
        "KPI export for Power BI: the rows given, as a real CSV/XLSX download, "
        "and a test of the configured workspace."
    )

    def __init__(self) -> None:
        self.tenant_id = os.getenv("RETAILOPS_POWERBI_TENANT_ID", "")
        self.client_id = os.getenv("RETAILOPS_POWERBI_CLIENT_ID", "")
        self.client_secret = os.getenv("RETAILOPS_POWERBI_CLIENT_SECRET", "")
        self.workspace_id = os.getenv("RETAILOPS_POWERBI_WORKSPACE_ID", "")

    def available(self) -> bool:
        return bool(self.tenant_id and self.client_id and self.client_secret and self.workspace_id)

    def status(self) -> str:
        return ConnectorStatus.CONFIGURED if self.available() else ConnectorStatus.DISABLED

    async def health(self) -> Dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "status": self.status(),
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    async def _acquire_token(self) -> str:
        import httpx

        url = _AAD_TOKEN_URL.format(tenant=self.tenant_id)
        data = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": _POWERBI_SCOPE,
        }
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(url, data=data)
                resp.raise_for_status()
                token = resp.json().get("access_token")
                if not token:
                    raise ConnectorError("Azure AD token response missing access_token")
                return token
        except ConnectorError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ConnectorError(f"Azure AD token request failed: {exc}", error_code="auth_failed") from exc

    async def test_connection(self) -> Dict[str, Any]:
        if not self.available():
            return {
                "ok": False,
                "status": ConnectorStatus.DISABLED,
                "message": (
                    "No Power BI workspace is configured, so none was tested: set "
                    "RETAILOPS_POWERBI_TENANT_ID/_CLIENT_ID/_CLIENT_SECRET/_WORKSPACE_ID."
                ),
            }
        import httpx

        try:
            token = await self._acquire_token()
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.get(
                    f"{_POWERBI_API}/groups/{self.workspace_id}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                resp.raise_for_status()
            return {"ok": True, "status": ConnectorStatus.CONNECTED, "message": "Power BI workspace reachable."}
        except ConnectorError as exc:
            return {"ok": False, "status": ConnectorStatus.ERROR, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": ConnectorStatus.ERROR, "message": f"Power BI request failed: {exc}"}

    async def pull(self, *, cursor: Optional[str] = None, since: Optional[str] = None) -> Dict[str, Any]:
        raise ConnectorError("Power BI here exports the rows it is given; it pulls nothing, and no rows are made up",
                             error_code="unsupported_operation")

    async def normalize(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [
            {
                "date": rec.get("date"),
                "store": rec.get("store_id"),
                "total_sales": rec.get("total_sales"),
                "transaction_count": rec.get("transaction_count"),
                "stockout_events": rec.get("stockout_events"),
                "supplier_delay_events": rec.get("supplier_delay_events"),
            }
            for rec in records
        ]

    async def push(self, operation: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if operation == "export_csv":
            return self._export_csv(payload)
        if operation == "export_xlsx":
            return self._export_xlsx(payload)
        raise ConnectorError(f"unsupported Power BI operation: {operation} (export_csv or export_xlsx)", error_code="unsupported_operation")

    def _rows_for_export(self, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        rows = payload.get("rows")
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) and r for r in rows):
            raise ConnectorError("there are no rows to export: give them in 'rows', a list of objects. None are made up", error_code="nothing_to_export")
        return rows

    @staticmethod
    def _columns(rows: List[Dict[str, Any]]) -> List[str]:
        """Every field of every row, in the order they come."""
        return list(dict.fromkeys(name for row in rows for name in row))

    def _export_csv(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        rows = self._rows_for_export(payload)
        buf = io.StringIO()
        if rows:
            writer = csv.DictWriter(buf, fieldnames=self._columns(rows))
            writer.writeheader()
            writer.writerows(rows)
        return {
            "ok": True,
            "status": "exported",
            "filename": "retailops-kpi-export.csv",
            "content_type": "text/csv",
            "content_base64": base64.b64encode(buf.getvalue().encode("utf-8")).decode("ascii"),
            "row_count": len(rows),
        }

    def _export_xlsx(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        rows = self._rows_for_export(payload)
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "RetailOps KPI"
        if rows:
            headers = self._columns(rows)
            for r, values in enumerate([headers, *([row.get(h) for h in headers] for row in rows)], 1):
                for c, value in enumerate(values, 1):
                    cell = ws.cell(row=r, column=c, value=value)
                    if isinstance(value, str):  # text stays text, also where it begins like a formula
                        cell.data_type = "s"
        buf = io.BytesIO()
        wb.save(buf)
        return {
            "ok": True,
            "status": "exported",
            "filename": "retailops-kpi-export.xlsx",
            "content_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "content_base64": base64.b64encode(buf.getvalue()).decode("ascii"),
            "row_count": len(rows),
        }



"""Facade for the ported <client> RetailOps connector contract.

Provenance: ported from <private-product>
backend/app/retailops/integrations/base.py (connector contract:
ConnectorStatus / ConnectorError / RetailConnector / GenericRestMixin) and
connectors/{pos,inventory_wms,supplier_edi,power_bi}.py. pos, inventory_wms
and supplier_edi read from a generic REST service when its address and key
are configured, and refuse otherwise; power_bi exports the rows it is given.
The connectors that were never built (CRM/loyalty, Entra ID, SAP/ERP, store
digital twin) are not here. No credentials are hardcoded, and no record is
made up.

The block surface dispatches to the connectors by connector_id: list /
status / health / test_connection / pull / normalize / push. A
ConnectorError raised by a connector is surfaced as a structured refusal
envelope — never as made-up output.
"""


from app.core.universal_base import UniversalBlock
from app.core.http_errors import mark_unavailable

_CONNECTORS: Dict[str, Any] = {}


def _connector_classes():
    global _CONNECTORS
    if _CONNECTORS:
        return _CONNECTORS
    for cls in (
        PosConnector,
        InventoryWmsConnector,
        SupplierEdiConnector,
        PowerBiConnector,
    ):
        _CONNECTORS[cls.connector_id] = cls
    return _CONNECTORS


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "retail_connectors", "status": status, "result": result, "error": error, "detail": detail}


class RetailConnectorsBlock(UniversalBlock):
    """Enterprise retail integration contract ported from <client>."""

    name = "retail_connectors"
    version = "1.0.0"
    description = (
        "Enterprise retail connector contract ported from "
        "<private-product> backend/app/retailops/integrations/base.py "
        "+ connectors/*.py: pos, inventory_wms and supplier_edi read from a "
        "generic REST service when RETAILOPS_*_BASE_URL/API_KEY are configured "
        "and refuse without them; power_bi exports the rows given as CSV/XLSX. "
        "No record is ever made up, and no page names itself as the next one."
    )
    layer = 3
    tags = ["retail", "connector", "integration", "pos", "wms", "edi", "<client>"]
    requires = []

    default_config = {}
    one_call = True

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "list"}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)

    async def process(self, input_data, params=None):
        payload = input_data if isinstance(input_data, dict) else {}
        action = str(payload.get("action", "list")).lower()
        connector_id = str(payload.get("connector_id", ""))
        try:
            if action == "list":
                return self._list(payload)
            cls = self._resolve(connector_id)
            if cls is None:
                return _envelope("error", error=f"unknown connector_id: {connector_id}", detail={"known": sorted(_connector_classes())})
            conn = cls()
            if action == "status":
                return _envelope("ok", {"connector_id": conn.connector_id, "status": conn.status(), "badges": [b.model_dump() for b in conn.badges()]})
            if action == "public_dict":
                return _envelope("ok", {"connector": conn.public_dict()})
            if action == "health":
                return _envelope("ok", {"health": await conn.health()})
            if action == "test_connection":
                return _envelope("ok", {"connection": await conn.test_connection()})
            if action == "pull":
                result = await conn.pull(cursor=payload.get("cursor"), since=payload.get("since"))
                return _envelope("ok", {"pull": result})
            if action == "normalize":
                records = payload.get("records")
                if not isinstance(records, list):
                    return _envelope("error", error="normalize requires a 'records' list")
                return _envelope("ok", {"normalized": await conn.normalize(records)})
            if action == "push":
                return await self._push(conn, payload)
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["list", "status", "public_dict", "health", "test_connection", "pull", "normalize", "push"]})
        except ConnectorError as exc:
            return _envelope("refused", error=str(exc), detail={"connector_id": connector_id, "error_code": exc.error_code, "action": action})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        told = (await super().execute(input_data, params))["result"]
        return told if "block_id" in told else _envelope("error", error=told.get("error"))

    def _resolve(self, connector_id: str):
        return _connector_classes().get(connector_id)

    def _list(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        cards = []
        for cls in _connector_classes().values():
            try:
                cards.append(cls().public_dict())
            except Exception as exc:  # noqa: BLE001 - one broken connector must not hide the rest
                cards.append({"connector_id": cls.connector_id, "error": str(exc), "error_kind": error_kind(exc)})
        return _envelope("ok", {"connectors": cards, "count": len(cards)})

    async def _push(self, conn, payload: Dict[str, Any]) -> Dict[str, Any]:
        operation = str(payload.get("operation", ""))
        body = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        # Rows said beside the input, or beside 'payload' in it, are the rows.
        if payload.get("rows") is not None:
            if body.get("rows") is not None and body["rows"] != payload["rows"]:
                return _envelope("error", error="rows are given twice and differ")
            body = {**body, "rows": payload["rows"]}
        if not operation:
            return _envelope("error", error="push requires an 'operation'")
        result = await conn.push(operation, body)
        if isinstance(result, dict) and result.get("ok") is False:
            return _envelope("refused", {"push": result}, error=result.get("message") or result.get("status"))
        return _envelope("ok", {"push": result})
