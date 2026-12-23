"""medical_ehr_connector, event_bus and formula_executor_v2 contracts.

medical_ehr_connector: client credentials are a real OAuth2 grant (it used
to answer "authenticated" and then call the server with no token), auth that
failed is an error, and the request (resource, ids, query, limit) is checked
before it becomes a URL. event_bus: defaults to its declared action,
refuses non-callable subscribers, and answers a request nobody can respond
to at once. formula_executor_v2: refuses non-text tasks and malformed
variables instead of stringifying them into a prompt or crashing.
"""

import asyncio
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.blocks.event_bus import EventBusBlock
from app.blocks.formula_executor_v2 import FormulaExecutorV2Block
from app.blocks.medical_ehr_connector import MedicalEHRConnectorBlock


@pytest.fixture(autouse=True)
def _the_operator_allows_code_here(monkeypatch):
    """Without this setting, or a runner, code that comes with a request is refused."""
    monkeypatch.delenv("SANDBOX_RUNNER_URL", raising=False)
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")


# ── a minimal FHIR + SMART token server on loopback ──────────────────────────


class _FhirServer:
    TOKEN = "tok-123"

    def __init__(self):
        self.requests = []
        self.metadata = (200, {"resourceType": "CapabilityStatement", "fhirVersion": "4.0.1"})
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                outer.requests.append(("GET", self.path, dict(self.headers)))
                if self.path == "/r4/.well-known/smart-configuration":
                    return self._send(200, {"token_endpoint": f"{outer.base}/token"})
                if self.path == "/r4/metadata":
                    return self._send(*outer.metadata)
                if self.headers.get("Authorization") != f"Bearer {outer.TOKEN}":
                    return self._send(401, {"resourceType": "OperationOutcome"})
                if self.path.startswith("/r4/Patient/p1"):
                    return self._send(200, {"resourceType": "Patient", "id": "p1",
                                            "name": [{"family": "Doe"}]})
                if self.path.startswith("/r4/Observation"):
                    return self._send(200, {"resourceType": "OperationOutcome",
                                            "issue": [{"code": "processing",
                                                       "diagnostics": "subject unknown"}]})
                return self._send(404, {"resourceType": "OperationOutcome"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode()
                outer.requests.append(("POST", self.path, dict(self.headers), body))
                expected = "Basic " + base64.b64encode(b"cid:secret").decode()
                if self.path == "/token" and self.headers.get("Authorization") == expected \
                        and "grant_type=client_credentials" in body:
                    return self._send(200, {"access_token": outer.TOKEN, "expires_in": 600})
                return self._send(401, {"error": "invalid_client"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fhir(monkeypatch):
    for name in ("FHIR_BASE_URL", "FHIR_ACCESS_TOKEN", "FHIR_CLIENT_ID", "FHIR_CLIENT_SECRET",
                 "FHIR_TOKEN_URL"):
        monkeypatch.delenv(name, raising=False)
    server = _FhirServer()
    yield server
    server.close()


def _ehr(fhir, **config):
    return MedicalEHRConnectorBlock(config={
        "fhir_base_url": f"{fhir.base}/r4", "fhir_access_token": "",
        "fhir_client_id": "cid", "fhir_client_secret": "secret", "fhir_token_url": "",
        **config,
    })


@pytest.mark.asyncio
async def test_health_probes_the_servers_capability_statement(fhir):
    out = await _ehr(fhir).process({}, {"action": "health"})
    assert out["status"] == "healthy" and out["healthy"] is True
    assert out["fhir_version"] == "4.0.1" and out["http_status"] == 200
    assert ("GET", "/r4/metadata") in [r[:2] for r in fhir.requests]


@pytest.mark.asyncio
async def test_health_without_a_server_is_not_healthy(fhir):
    out = await MedicalEHRConnectorBlock(config={
        "fhir_base_url": "", "fhir_access_token": "", "fhir_client_id": "",
        "fhir_client_secret": ""}).process({}, {"action": "health"})
    assert out["status"] == "unconfigured" and out["healthy"] is False
    assert "FHIR_BASE_URL" in out["missing"]


@pytest.mark.asyncio
async def test_health_reports_a_server_that_is_not_fhir(fhir):
    fhir.metadata = (200, {"resourceType": "OperationOutcome"})
    out = await _ehr(fhir).process({}, {"action": "health"})
    assert out["status"] == "unhealthy" and out["healthy"] is False
    fhir.metadata = (503, {"resourceType": "OperationOutcome"})
    out = await _ehr(fhir).process({}, {"action": "health"})
    assert out["status"] == "unhealthy" and out["http_status"] == 503


@pytest.mark.asyncio
async def test_health_reports_an_unreachable_server(fhir):
    base = fhir.base
    fhir.close()
    out = await MedicalEHRConnectorBlock(config={
        "fhir_base_url": f"{base}/r4", "fhir_access_token": "t", "timeout_seconds": 2,
    }).process({}, {"action": "health"})
    assert out["status"] == "unreachable" and out["healthy"] is False


@pytest.mark.asyncio
async def test_health_without_credentials_is_degraded(fhir):
    out = await _ehr(fhir, fhir_client_id="", fhir_client_secret="").process(
        {}, {"action": "health"})
    assert out["status"] == "degraded" and out["healthy"] is False


@pytest.mark.asyncio
async def test_client_credentials_obtain_a_token_and_use_it(fhir):
    env = await _ehr(fhir).execute({"resource": "Patient", "resource_id": "p1"}, {"action": "fetch"})
    assert env["status"] == "success", env
    assert env["result"]["event"]["normalized_data"]["count"] == 1
    posts = [r for r in fhir.requests if r[0] == "POST"]
    assert posts and posts[0][1] == "/token"


@pytest.mark.asyncio
async def test_rejected_client_credentials_fail_auth(fhir):
    env = await _ehr(fhir, fhir_client_secret="wrong").execute(None, {"action": "auth"})
    assert env["status"] == "error"
    assert env["result"]["auth"]["authenticated"] is False


@pytest.mark.asyncio
async def test_an_operation_outcome_is_not_a_fetched_resource(fhir):
    env = await _ehr(fhir).execute({"resource": "Observation", "patient_id": "p1"}, {"action": "fetch"})
    assert env["status"] == "error"
    assert "OperationOutcome" in env["result"]["error"]
    assert "subject unknown" in env["result"]["error"]


@pytest.mark.asyncio
async def test_http_errors_are_reported_with_their_status(fhir):
    env = await _ehr(fhir).execute({"resource": "Patient", "resource_id": "nobody"}, {"action": "fetch"})
    assert env["status"] == "error"
    assert env["result"]["http_status"] == 404


@pytest.mark.parametrize("payload, params, fragment", [
    ({"resource": "../admin"}, {"action": "fetch"}, "resource must be one of"),
    ({"resource": "Patient", "resource_id": "a/b"}, {"action": "fetch"}, "FHIR id"),
    ({"resource": "Observation", "limit": 0}, {"action": "fetch"}, "limit"),
    ({"resource": "Observation", "query": "status=final"}, {"action": "fetch"}, "query"),
    ({}, {"action": "sync"}, "Unknown action"),
])
@pytest.mark.asyncio
async def test_malformed_ehr_requests_are_refused_before_any_call(fhir, payload, params, fragment):
    env = await _ehr(fhir).execute(payload, params)
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]
    assert fhir.requests == []


@pytest.mark.asyncio
async def test_ehr_refuses_non_object_input(fhir):
    env = await _ehr(fhir).execute(["Patient"], {"action": "fetch"})
    assert env["status"] == "error"


# ── event_bus ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_event_bus_defaults_to_publish():
    env = await EventBusBlock().execute({"topic": "chat.response", "payload": {"x": 1}}, {})
    assert env["status"] == "success", env
    assert env["result"]["published"] is True


@pytest.mark.asyncio
async def test_event_bus_delivers_to_an_in_process_subscriber():
    bus = EventBusBlock()
    seen = []
    await bus.execute({"topic": "jobs.*", "handler": seen.append}, {"action": "subscribe"})
    env = await bus.execute({"topic": "jobs.done", "payload": {"id": 7}}, {"action": "publish"})
    assert env["result"]["delivered"] == 1
    assert seen[0]["payload"] == {"id": 7}


@pytest.mark.asyncio
async def test_event_bus_request_with_a_responder_round_trips():
    bus = EventBusBlock()

    def responder(event):
        cid = event["payload"]["cid"]
        asyncio.get_event_loop().call_soon(
            lambda: asyncio.ensure_future(bus.execute({"correlation_id": cid, "response": {"ok": 1}},
                                                      {"action": "respond"})))

    await bus.execute({"topic": "request.pricing", "handler": responder}, {"action": "subscribe"})
    env = await bus.execute({"target_block": "pricing", "payload": {}, "timeout": 5}, {"action": "request"})
    assert env["status"] == "success", env
    assert env["result"]["response"] == {"ok": 1}


@pytest.mark.asyncio
async def test_event_bus_request_without_a_responder_fails_fast():
    loop = asyncio.get_event_loop()
    started = loop.time()
    env = await EventBusBlock().execute({"target_block": "pricing"}, {"action": "request"})
    assert env["status"] == "error"
    assert "no responder" in env["result"]["error"]
    assert loop.time() - started < 2


@pytest.mark.parametrize("payload, params, fragment", [
    ({"topic": "jobs", "handler": "http://hook"}, {"action": "subscribe"}, "callable"),
    ({"topic": 5}, {"action": "publish"}, "topic required"),
    ({"topic": "jobs.*"}, {"action": "publish"}, "concrete topic"),
    ({"target_block": "x", "timeout": -1}, {"action": "request"}, "timeout"),
    ({"correlation_id": 9}, {"action": "respond"}, "correlation_id"),
    ({}, {"action": "broadcast"}, "Unknown action"),
])
@pytest.mark.asyncio
async def test_event_bus_refusals(payload, params, fragment):
    env = await EventBusBlock().execute(payload, params)
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]


@pytest.mark.asyncio
async def test_event_bus_refuses_non_object_input():
    env = await EventBusBlock().execute([1, 2], {"action": "publish"})
    assert env["status"] == "error"


# ── formula_executor_v2 ──────────────────────────────────────────────────────


@pytest.mark.parametrize("payload, fragment", [
    ({"task": {"a": 1}}, "must be a string"),
    ([1, 2], "input must be"),
    (42, "input must be"),
    ({"task": "area", "variables": [10, 8]}, "variables must be an object"),
    ({"task": "area", "variables": {"length m": 10}}, "identifiers"),
    ({"task": "area", "session": {"code_cache": {}}}, "session"),
    ({"variables": {"a": 1}}, "No task"),
])
@pytest.mark.asyncio
async def test_formula_refuses_malformed_requests_without_calling_the_llm(payload, fragment):
    block = FormulaExecutorV2Block()
    calls = []

    async def llm(prompt):
        calls.append(prompt)
        return "result = 1"

    block._call_llm = llm
    env = await block.execute(payload, {})
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]
    assert calls == []


@pytest.mark.asyncio
async def test_formula_missing_key_is_not_retried(monkeypatch):
    monkeypatch.delenv("KIMI_API_KEY", raising=False)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)
    env = await FormulaExecutorV2Block().execute({"task": "area of a 10 by 8 slab"}, {})
    assert env["status"] == "error"
    assert env["result"]["attempts"] == 1
    assert env["result"]["error_kind"] == "unavailable"


@pytest.mark.asyncio
async def test_formula_runs_a_valid_request():
    block = FormulaExecutorV2Block()

    async def llm(prompt):
        return "result = length_m * width_m"

    block._call_llm = llm
    env = await block.execute({"task": "slab area", "variables": {"length_m": 10, "width_m": 8}}, {})
    assert env["status"] == "success", env
    assert env["result"]["result"] == 80
