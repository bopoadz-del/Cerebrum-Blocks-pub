"""Medical EHR connector — FHIR R4 fetch via httpx with env-based auth."""

from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx

from app.blocks.core.base_connector import BaseConnector
from app.core.connector_events import (
    ConnectorEvent,
    MedicationRequest,
    Observation,
    Patient,
)
from app.core.http_errors import mark_unavailable, UNAVAILABLE

import logging

logger = logging.getLogger(__name__)


class MedicalEHRConnectorBlock(BaseConnector):
    name = "medical_ehr_connector"
    version = "1.0.0"
    description = "Fetch FHIR Patient, Observation, and MedicationRequest resources from an EHR"
    layer = 2
    tags = ["connector", "medical", "fhir", "ehr", "healthcare"]
    connector_source = "medical_ehr"

    default_config = {
        "fhir_base_url": os.getenv("FHIR_BASE_URL", ""),
        "fhir_access_token": os.getenv("FHIR_ACCESS_TOKEN", ""),
        "fhir_client_id": os.getenv("FHIR_CLIENT_ID", ""),
        "fhir_client_secret": os.getenv("FHIR_CLIENT_SECRET", ""),
        # OAuth2 token endpoint for client credentials; discovered from the
        # server's SMART configuration when not set.
        "fhir_token_url": os.getenv("FHIR_TOKEN_URL", ""),
        "fhir_scope": os.getenv("FHIR_SCOPE", "system/*.read"),
        "timeout_seconds": 30,
    }

    ACTIONS = ("fetch", "auth", "health")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('auth', 'health')
    # FHIR R4 logical id: [A-Za-z0-9\-\.]{1,64}
    _FHIR_ID = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")
    MAX_LIMIT = 1000

    _RESOURCE_MODELS = {
        "Patient": Patient,
        "Observation": Observation,
        "MedicationRequest": MedicationRequest,
    }

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"resource": "Patient", "patient_id": "123"}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "event", "type": "json", "label": "Connector Event"},
                {"name": "resources", "type": "json", "label": "FHIR Resources"},
            ],
        },
        "params": [
            {
                "name": "action",
                "type": "select",
                "label": "Action",
                "options": ["fetch", "auth", "health"],
                "default": "fetch",
            },
            {
                "name": "resource",
                "type": "select",
                "label": "FHIR Resource",
                "options": ["Patient", "Observation", "MedicationRequest"],
                "default": "Patient",
            },
            {
                "name": "resource_type",
                "type": "select",
                "label": "Resource type (alias)",
                "options": ["Patient", "Observation", "MedicationRequest"],
                "default": "Observation",
            },
            {
                "name": "patient_id",
                "type": "text",
                "label": "Patient ID",
            },
            {
                "name": "limit",
                "type": "number",
                "label": "Max results",
                "default": 20,
            },
        ],
        "quick_actions": [
            {"icon": "🏥", "label": "Fetch patient", "prompt": "Fetch FHIR Patient by ID"},
        ],
    }

    def _base_url(self) -> str:
        return (
            self.config.get("fhir_base_url")
            or os.getenv("FHIR_BASE_URL", "")
        ).rstrip("/")

    def _token(self) -> str:
        configured = (
            self.config.get("fhir_access_token")
            or os.getenv("FHIR_ACCESS_TOKEN", "")
        )
        if configured:
            return configured
        cached = getattr(self, "_oauth_token", None)
        if cached and cached[1] > time.time():
            return cached[0]
        return ""

    def _client_credentials(self):
        client_id = self.config.get("fhir_client_id") or os.getenv("FHIR_CLIENT_ID", "")
        client_secret = self.config.get("fhir_client_secret") or os.getenv("FHIR_CLIENT_SECRET", "")
        return client_id, client_secret

    async def _token_endpoint(self, client: "httpx.AsyncClient", base: str) -> str:
        configured = self.config.get("fhir_token_url") or os.getenv("FHIR_TOKEN_URL", "")
        if configured:
            return configured
        resp = await client.get(
            f"{base}/.well-known/smart-configuration", headers={"Accept": "application/json"}
        )
        resp.raise_for_status()
        endpoint = resp.json().get("token_endpoint")
        if not isinstance(endpoint, str) or not endpoint:
            raise ValueError("server's SMART configuration has no token_endpoint; set FHIR_TOKEN_URL")
        return endpoint

    async def _obtain_client_credentials_token(self, base: str) -> Dict[str, Any]:
        """OAuth2 client_credentials grant (SMART backend services, client
        secret basic). The token is kept until shortly before it expires."""
        client_id, client_secret = self._client_credentials()
        timeout = float(self.config.get("timeout_seconds", 30))
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                token_url = await self._token_endpoint(client, base)
                resp = await client.post(
                    token_url,
                    data={
                        "grant_type": "client_credentials",
                        "scope": self.config.get("fhir_scope") or "system/*.read",
                    },
                    auth=(client_id, client_secret),
                    headers={"Accept": "application/json"},
                )
                resp.raise_for_status()
                body = resp.json()
        except httpx.HTTPStatusError as e:
            return {"authenticated": False,
                    "error": f"token endpoint answered HTTP {e.response.status_code}"}
        except httpx.HTTPError as e:
            return {"authenticated": False, "error": f"token endpoint unreachable: {type(e).__name__}",
                    "error_kind": UNAVAILABLE}
        except ValueError as e:
            return {"authenticated": False, "error": str(e)}
        token = body.get("access_token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            return {"authenticated": False, "error": "token endpoint returned no access_token"}
        expires_in = body.get("expires_in")
        lifetime = float(expires_in) if isinstance(expires_in, (int, float)) and expires_in > 0 else 300.0
        self._oauth_token = (token, time.time() + max(lifetime - 30, 1))
        return {"authenticated": True, "method": "client_credentials", "base_url": base}

    async def authenticate(self) -> Dict[str, Any]:
        base = self._base_url()
        if not base:
            return {"authenticated": False, "error": "FHIR_BASE_URL not configured", "error_kind": UNAVAILABLE}
        configured = self.config.get("fhir_access_token") or os.getenv("FHIR_ACCESS_TOKEN", "")
        if configured:
            return {"authenticated": True, "method": "bearer_token", "base_url": base}
        if self._token():
            return {"authenticated": True, "method": "client_credentials", "base_url": base}
        client_id, client_secret = self._client_credentials()
        if client_id and client_secret:
            return await self._obtain_client_credentials_token(base)
        return {"authenticated": False, "error": "FHIR_ACCESS_TOKEN or client credentials required",
                "error_kind": UNAVAILABLE}

    async def _health(self) -> Dict[str, Any]:
        """Health is measured, never assumed: the configured FHIR server must
        answer ``GET [base]/metadata`` with its CapabilityStatement (the FHIR
        R4 conformance endpoint, open without a token). An unconfigured or
        unreachable server is reported as such, with what is missing."""
        report: Dict[str, Any] = {
            "connector": self.connector_source, "block": self.name, "version": self.version,
        }
        base = self._base_url()
        client_id, client_secret = self._client_credentials()
        auth_configured = bool(
            self.config.get("fhir_access_token") or os.getenv("FHIR_ACCESS_TOKEN", "")
            or (client_id and client_secret)
        )
        report["auth_configured"] = auth_configured
        if not base:
            missing = ["FHIR_BASE_URL"] + ([] if auth_configured else
                                           ["FHIR_ACCESS_TOKEN or FHIR_CLIENT_ID+FHIR_CLIENT_SECRET"])
            return {**report, "status": "unconfigured", "healthy": False, "missing": missing}
        report["base_url"] = base
        timeout = float(self.config.get("timeout_seconds", 30))
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(f"{base}/metadata",
                                        headers={"Accept": "application/fhir+json"})
            latency_ms = round((time.monotonic() - started) * 1000, 1)
        except httpx.HTTPError as e:
            return {**report, "status": "unreachable", "healthy": False,
                    "error": f"FHIR server unreachable: {type(e).__name__}"}
        report["latency_ms"] = latency_ms
        report["http_status"] = resp.status_code
        if resp.status_code != 200:
            return {**report, "status": "unhealthy", "healthy": False,
                    "error": f"FHIR server answered HTTP {resp.status_code} on /metadata"}
        try:
            body = resp.json()
        except ValueError:
            body = None
        kind = body.get("resourceType") if isinstance(body, dict) else None
        if kind != "CapabilityStatement":
            return {**report, "status": "unhealthy", "healthy": False,
                    "error": f"/metadata answered {kind or 'a non-FHIR body'}, not CapabilityStatement"}
        report["fhir_version"] = body.get("fhirVersion")
        if not auth_configured:
            return {**report, "status": "degraded", "healthy": False,
                    "missing": ["FHIR_ACCESS_TOKEN or FHIR_CLIENT_ID+FHIR_CLIENT_SECRET"]}
        return {**report, "status": "healthy", "healthy": True}

    def _request(self, input_data: Any, params: Dict):
        """(resource, resource_id, query, None) or (None, None, None, problem)."""
        data = input_data if isinstance(input_data, dict) else {}
        resource = (
            params.get("resource")
            or params.get("resource_type")
            or data.get("resource")
            or data.get("resource_type")
            or "Patient"
        )
        if resource not in self._RESOURCE_MODELS:
            return None, None, None, (
                f"resource must be one of {', '.join(self._RESOURCE_MODELS)} (got {resource!r})"
            )
        ids = {}
        for key in ("resource_id", "id", "patient_id"):
            value = data.get(key) if data.get(key) is not None else params.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or not self._FHIR_ID.match(value):
                return None, None, None, f"{key} must be a FHIR id ([A-Za-z0-9-.], 1-64 chars)"
            ids[key] = value
        query = data.get("query") if data.get("query") is not None else params.get("query")
        if query is not None:
            if not isinstance(query, dict) or not all(
                isinstance(k, str) and isinstance(v, (str, int, float)) and not isinstance(v, bool)
                for k, v in query.items()
            ):
                return None, None, None, "query must be an object of FHIR search parameters (string -> scalar)"
            query = {k: str(v) for k, v in query.items()}
        limit = params.get("limit") if params.get("limit") is not None else data.get("limit")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)
                                  or not 1 <= limit <= self.MAX_LIMIT):
            return None, None, None, f"limit must be an integer between 1 and {self.MAX_LIMIT}"

        resource_id = ids.get("resource_id") or ids.get("id")
        if not resource_id and resource == "Patient":
            resource_id = ids.get("patient_id")
        if resource_id:
            return resource, resource_id, None, None
        query = dict(query or {})
        if ids.get("patient_id") and resource != "Patient":
            query.setdefault("subject", f"Patient/{ids['patient_id']}")
        if limit is not None:
            query["_count"] = str(limit)
        return resource, None, query or None, None

    async def fetch_raw(self, input_data: Any, params: Dict) -> Any:
        resource, resource_id, query, problem = self._request(input_data, params)
        if problem:
            raise ValueError(problem)

        base = self._base_url()
        if not base:
            raise mark_unavailable(ValueError("FHIR_BASE_URL not configured"))

        url = f"{base}/{resource}/{resource_id}" if resource_id else f"{base}/{resource}"
        headers = {"Accept": "application/fhir+json"}
        token = self._token()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        timeout = float(self.config.get("timeout_seconds", 30))
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers=headers, params=query)
            resp.raise_for_status()
            return resp.json()

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if input_data is not None and not isinstance(input_data, dict):
            return {"status": "error",
                    "error": f"input must be an object (got {type(input_data).__name__})"}
        data = input_data or {}
        action = params.get("action") or data.get("action") or "fetch"
        if action not in self.ACTIONS:
            return {"status": "error", "error": f"Unknown action: {action}",
                    "valid_actions": list(self.ACTIONS)}
        if action == "health":
            return await self._health()
        if action == "auth":
            auth = await self.authenticate()
            if not auth.get("authenticated"):
                return {"status": "error", "error": auth.get("error", "Authentication failed"),
                        "error_kind": auth.get("error_kind"), "auth": auth}
            return {"status": "success", "auth": auth}

        resource, _, _, problem = self._request(data, params)
        if problem:
            return {"status": "error", "error": problem}
        auth = await self.authenticate()
        if not auth.get("authenticated"):
            return {"status": "error", "error": auth.get("error", "Authentication failed"),
                    "error_kind": auth.get("error_kind"), "auth": auth}
        try:
            raw = await self.fetch_raw(data, params)
        except httpx.HTTPStatusError as e:
            return {"status": "error", "http_status": e.response.status_code,
                    "error": f"FHIR server answered HTTP {e.response.status_code}"}
        except httpx.HTTPError as e:
            return {"status": "error", "error": f"FHIR server unreachable: {type(e).__name__}",
                    "error_kind": UNAVAILABLE}
        except ValueError:
            return {"status": "error", "error": "FHIR server answered with a body that is not JSON"}
        kind = raw.get("resourceType") if isinstance(raw, dict) else None
        if kind not in ("Bundle", resource):
            detail = ""
            if kind == "OperationOutcome":
                issues = raw.get("issue") or []
                first = issues[0] if issues and isinstance(issues[0], dict) else {}
                detail = f": {first.get('diagnostics') or first.get('code') or ''}".rstrip(": ")
            return {"status": "error",
                    "error": f"FHIR server answered {kind or 'a non-FHIR body'}, not {resource}{detail}"}
        event = self.normalize(raw, {**params, "resource": resource}, data)
        return {
            "status": "success",
            "event": event.model_dump(mode="json"),
            "connector": self.connector_source,
        }

    def normalize(
        self, raw: Any, params: Optional[Dict] = None, input_data: Any = None
    ) -> ConnectorEvent:
        data = input_data if isinstance(input_data, dict) else {}
        resource = (
            (params or {}).get("resource")
            or (params or {}).get("resource_type")
            or data.get("resource")
            or data.get("resource_type", "Patient")
        )
        parsed = self._parse_fhir_bundle(raw, resource)
        return ConnectorEvent(
            source=self.connector_source,
            event_type=f"fhir.{resource.lower()}.fetched",
            payload={"raw": raw if isinstance(raw, dict) else {"data": raw}},
            normalized_data={
                "resource": resource,
                "count": len(parsed),
                "resources": [r.model_dump(mode="json") for r in parsed],
            },
            tags=["medical", "fhir", resource.lower()],
        )

    def _parse_fhir_bundle(self, raw: Any, resource: str) -> List[Any]:
        model = self._RESOURCE_MODELS.get(resource, Patient)
        if not isinstance(raw, dict):
            return []
        if raw.get("resourceType") == "Bundle":
            entries = raw.get("entry", [])
            results = []
            for entry in entries:
                res = entry.get("resource") if isinstance(entry, dict) else None
                if res and res.get("resourceType") == resource:
                    try:
                        results.append(model.model_validate(res))
                    except Exception as e:
                        logger.warning("medical_ehr_connector: skipped a %s entry that does not "
                                       "validate: %s", resource, e)
            return results
        if raw.get("resourceType") == resource:
            try:
                return [model.model_validate(raw)]
            except Exception as e:
                logger.warning("medical_ehr_connector: the %s resource does not validate: %s",
                               resource, e)
                return []
        return []
