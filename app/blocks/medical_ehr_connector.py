"""Medical EHR connector — FHIR R4 fetch via httpx with env-based auth.

Whose records are asked for is said once: by ``patient_id``, by the id of a Patient, or by ``subject`` or ``patient`` in a
query. What the product says beside the input is not the input's to change, by any of these ways. When a patient is named,
every record of the answer has to be of that patient; one that is not, or does not say whose it is, and nothing is given.
"""

from __future__ import annotations

import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

import httpx

from app.blocks.core.base_connector import BaseConnector
from app.core.connector_events import (
    ConnectorEvent,
    MedicationRequest,
    Observation,
    Patient,
)
from app.core.http_errors import mark_unavailable, UNAVAILABLE
from app.core.one_call import NotOneCall, one_call

import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Ask:
    """One request to the server: a resource by its id, or a search; and whose records may come back, when that is said."""

    resource: str
    resource_id: Optional[str] = None
    query: Optional[Dict[str, str]] = None
    patients: Optional[FrozenSet[str]] = None


class _Refused(ValueError):
    """Why the request is not made, or its answer not given."""


class MedicalEHRConnectorBlock(BaseConnector):
    name = "medical_ehr_connector"
    version = "1.0.0"
    description = "Fetch FHIR Patient, Observation, and MedicationRequest resources from an EHR"
    layer = 2
    tags = ["connector", "medical", "fhir", "ehr", "healthcare"]
    connector_source = "medical_ehr"

    server_words = ()  # a word it does not know is refused, the server's too
    TAKES = ("action", "resource", "resource_id", "patient_id", "query", "limit")
    #: Names of one field.
    SAME = (("resource", "resource_type"), ("resource_id", "id"))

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
    _FHIR_ID = re.compile(r"(?!\.+$)[A-Za-z0-9\-.]{1,64}")
    #: How a record names the patient it is of: "Patient/123", with the server's address before it or a version behind it.
    _PATIENT = re.compile(r"(?:(?P<server>https?://.+)/)?Patient/(?P<id>[A-Za-z0-9\-.]{1,64})(?:/_history/[A-Za-z0-9\-.]{1,64})?")
    #: The search parameters that say whose records are asked for.
    _WHOSE = ("subject", "patient")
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

    def _request(self, input_data: Any, params: Dict) -> _Ask:
        """What is asked of the server. ``params`` is what the product says, ``input_data`` may be what a request sent."""
        given = one_call(input_data, params, self.TAKES, self.SAME)
        resource = given.get("resource") or "Patient"
        if resource not in self._RESOURCE_MODELS:
            raise _Refused(f"resource must be one of {', '.join(self._RESOURCE_MODELS)} (got {resource!r})")
        for key in ("resource_id", "patient_id"):
            value = given.get(key)
            if value is not None and (not isinstance(value, str) or not self._FHIR_ID.fullmatch(value)):
                raise _Refused(f"{key} must be a FHIR id ([A-Za-z0-9-.], 1-64 chars)")
        query = given.get("query")
        if query is not None:
            if not isinstance(query, dict) or not all(
                isinstance(k, str) and isinstance(v, (str, int, float)) and not isinstance(v, bool)
                for k, v in query.items()
            ):
                raise _Refused("query must be an object of FHIR search parameters (string -> scalar)")
            query = {k: str(v) for k, v in query.items()}
        limit = given.get("limit")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)
                                  or not 1 <= limit <= self.MAX_LIMIT):
            raise _Refused(f"limit must be an integer between 1 and {self.MAX_LIMIT}")

        patient, resource_id = given.get("patient_id"), given.get("resource_id")
        if resource == "Patient":
            if patient and resource_id and patient != resource_id:
                raise _Refused("patient_id and resource_id name two patients: give one")
            patient = resource_id = resource_id or patient
        if resource_id:
            if query:
                raise _Refused("an id names one record and a query searches for records: give one of the two")
            return _Ask(resource, resource_id, None, frozenset({patient}) if patient else None)
        query, patients = self._whose_records(resource, query or {}, patient)
        if limit is not None:
            if query.get("_count", str(limit)) != str(limit):
                raise _Refused("limit and the query's _count are given and differ: give one")
            query["_count"] = str(limit)
        return _Ask(resource, None, query or None, patients)

    def _whose_records(self, resource: str, query: Dict[str, str], patient: Optional[str]) -> Tuple[Dict[str, str], Optional[FrozenSet[str]]]:
        """(the query, with the patient in it; the patients whose records may come back, None when nobody is named)."""
        if resource == "Patient":
            ids = query.get("_id")
            return query, frozenset(ids.split(",")) if ids else None
        named = {key: value for key, value in query.items() if re.split(r"[:.]", key.strip().lower())[0] in self._WHOSE}
        asked: List[Optional[str]] = []
        for key, value in named.items():
            plain = key in (*self._WHOSE, *(f"{name}:Patient" for name in self._WHOSE))
            asked += [self._patient_of(one if "/" in one else f"Patient/{one}") if plain else None for one in value.split(",")]
        if patient:
            if set(asked) - {patient}:
                raise _Refused("patient_id says whose records are asked for, and the query asks for others: leave the patient out of the query")
            return {**{k: v for k, v in query.items() if k not in named}, "subject": f"Patient/{patient}"}, frozenset({patient})
        # a search by something else of the patient, such as subject.name, names nobody whose records could be told apart
        return query, frozenset(asked) if asked and None not in asked else None

    def _patient_of(self, reference: Any) -> Optional[str]:
        """The id of the patient a reference names; None when it names none of this server."""
        found = self._PATIENT.fullmatch(reference) if isinstance(reference, str) else None
        if found is None or (found["server"] and found["server"].rstrip("/").lower() != self._base_url().lower()):
            return None
        return found["id"]

    def _not_what_was_asked(self, raw: Dict[str, Any], ask: _Ask) -> str:
        """Why nothing of the server's answer can be given, or ""."""
        if ask.resource_id and [held.get("id") for held in _records(raw) if held.get("resourceType") == ask.resource] != [ask.resource_id]:
            return f"the server answered with another record than the {ask.resource} asked for, so nothing of it is given"
        if ask.patients is None:
            return ""
        for held in _records(raw):
            if held.get("resourceType") == "Patient":
                whose = [held.get("id")]
            elif held.get("resourceType") == ask.resource:
                said = held.get("subject")
                whose = [self._patient_of(said.get("reference") if isinstance(said, dict) else None)]
            else:  # what came along with the records, as a query may ask: it may name no other patient, wherever in it
                whose = [self._patient_of(name) or name for name in _references(held) if "Patient/" in name]
            if None in whose:
                return "the server answered with a record that does not say it is of the patient asked for, so nothing of it is given"
            if set(whose) - ask.patients:
                return "the server answered with a record of another patient than the one asked for, so nothing of it is given"
        return ""

    async def fetch_raw(self, input_data: Any, params: Dict) -> Any:
        return await self._get(self._request(input_data, params))

    async def _get(self, ask: _Ask) -> Any:
        base = self._base_url()
        if not base:
            raise mark_unavailable(ValueError("FHIR_BASE_URL not configured"))

        url = f"{base}/{ask.resource}/{ask.resource_id}" if ask.resource_id else f"{base}/{ask.resource}"
        headers = {"Accept": "application/fhir+json"}
        token = self._token()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        timeout = float(self.config.get("timeout_seconds", 30))
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers=headers, params=ask.query)
            resp.raise_for_status()
            return resp.json()

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if input_data is not None and not isinstance(input_data, dict):
            return {"status": "error",
                    "error": f"input must be an object (got {type(input_data).__name__})"}
        try:
            action = one_call(input_data, params, self.TAKES, self.SAME).get("action") or "fetch"
        except NotOneCall as e:
            return {"status": "error", "error": str(e)}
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

        try:
            ask = self._request(input_data, params)
        except _Refused as e:
            return {"status": "error", "error": str(e)}
        resource = ask.resource
        auth = await self.authenticate()
        if not auth.get("authenticated"):
            return {"status": "error", "error": auth.get("error", "Authentication failed"),
                    "error_kind": auth.get("error_kind"), "auth": auth}
        try:
            raw = await self._get(ask)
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
        if wrong := self._not_what_was_asked(raw, ask):
            return {"status": "error", "error": wrong}
        event = self.normalize(raw, {"resource": resource})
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
        parsed, said = self._parse_fhir_bundle(raw, resource)
        return ConnectorEvent(
            source=self.connector_source,
            event_type=f"fhir.{resource.lower()}.fetched",
            payload={"raw": raw if isinstance(raw, dict) else {"data": raw}},
            normalized_data={
                "resource": resource,
                "count": len(parsed),
                "resources": [r.model_dump(mode="json") for r in parsed],
                **said,
            },
            tags=["medical", "fhir", resource.lower()],
        )

    def _parse_fhir_bundle(self, raw: Any, resource: str) -> Tuple[List[Any], Dict[str, Any]]:
        """(the records of the resource, what the records do not show: each that could not be read, what else came, and
        whether the server has more). The whole answer stands in the event's payload."""
        model = self._RESOURCE_MODELS.get(resource, Patient)
        results: List[Any] = []
        not_read: List[Dict[str, Any]] = []
        empty: List[str] = []
        elsewhere: set = set()
        others: Counter = Counter()
        records = _records(raw)
        for place, held in enumerate(records, 1):
            if held.get("resourceType") != resource:
                others[str(held.get("resourceType") or "without a type")[:60]] += 1
                continue
            name = f"{resource}/{held['id']}" if held.get("id") else f"record {place}"
            try:
                results.append(model.model_validate(_without_nulls(held, name, empty)))
            except ValueError as e:
                fields = sorted({".".join(map(str, fault["loc"])) for fault in e.errors()}) if hasattr(e, "errors") else []
                not_read.append({"record": name, "fields": fields})
                logger.warning("medical_ehr_connector: a %s does not validate: %s", resource, ", ".join(fields))  # no value of a patient in a log
                continue
            shown = {field.alias or key for key, field in model.model_fields.items()} | {"resourceType", "meta"}
            elsewhere |= {key for key in held if key not in shown and not key.startswith("_")}
        said: Dict[str, Any] = {}
        if not_read:
            said["not_read"] = not_read
        if empty:
            said["held_back_by_the_server"] = empty
        if others:
            said["other_entries"] = dict(others)
        if elsewhere:
            said["only_in_payload"] = sorted(elsewhere)
        if isinstance(raw, dict) and raw.get("resourceType") == "Bundle":
            said.update(_more(raw, len(results) + len(not_read)))
        return results, said


def _records(raw: Any) -> List[Dict[str, Any]]:
    """Every record of an answer: those of a bundle, or the one it is."""
    if not isinstance(raw, dict):
        return []
    if raw.get("resourceType") != "Bundle":
        return [raw]
    entries = raw.get("entry")
    held = [entry.get("resource") if isinstance(entry, dict) else None for entry in (entries if isinstance(entries, list) else [])]
    return [one if isinstance(one, dict) else {} for one in held]


def _references(held: Any) -> List[str]:
    """Every reference in a record, however deep."""
    if isinstance(held, dict):
        own = [held["reference"]] if isinstance(held.get("reference"), str) else []
        return own + [name for value in held.values() for name in _references(value)]
    return [name for value in held for name in _references(value)] if isinstance(held, list) else []


def _without_nulls(held: Any, where: str, empty: List[str]) -> Any:
    """The record without its nulls. FHIR puts one in a list for a value that is held back, as a first name that is masked:
    each such place is added to ``empty``."""
    if isinstance(held, dict):
        return {key: _without_nulls(value, f"{where}.{key}", empty) for key, value in held.items() if value is not None and not key.startswith("_")}
    if isinstance(held, list):
        empty += [f"{where}[{at}]" for at, value in enumerate(held) if value is None]
        return [_without_nulls(value, f"{where}[{at}]", empty) for at, value in enumerate(held) if value is not None]
    return held


def _more(raw: Dict[str, Any], here: int) -> Dict[str, Any]:
    """Whether the server has more records than the page it sent. It may give no total, and only a link to the next page."""
    links, total = raw.get("link"), raw.get("total")
    total = total if isinstance(total, int) and not isinstance(total, bool) else None
    following = any(isinstance(link, dict) and link.get("relation") == "next" for link in (links if isinstance(links, list) else []))
    more = following or (total is not None and total > here)
    note = {"note": f"The server has more than these: {here} of {total if total is not None else 'an unknown number'} are here. "
                    "Ask for more with limit, or for fewer with the query."} if more else {}
    return {"total_on_server": total, "more_on_server": more, **note}
