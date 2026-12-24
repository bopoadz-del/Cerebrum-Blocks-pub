"""Tests for medical EHR FHIR connector (mocked httpx)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.blocks.medical_ehr_connector import MedicalEHRConnectorBlock


PATIENT_BUNDLE = {
    "resourceType": "Bundle",
    "entry": [
        {
            "resource": {
                "resourceType": "Patient",
                "id": "pat-1",
                "name": [{"family": "Doe", "given": ["Jane"]}],
                "birthDate": "1990-01-01",
                "gender": "female",
            }
        }
    ],
}


@pytest.fixture
def ehr_block():
    block = MedicalEHRConnectorBlock(config={
        "fhir_base_url": "https://fhir.test/r4",
        "fhir_access_token": "test-token",
    })
    return block


@pytest.mark.asyncio
async def test_auth_with_token(ehr_block):
    auth = await ehr_block.authenticate()
    assert auth["authenticated"] is True
    assert auth["method"] == "bearer_token"


@pytest.mark.asyncio
async def test_auth_fails_without_config():
    block = MedicalEHRConnectorBlock(config={"fhir_base_url": "", "fhir_access_token": ""})
    auth = await block.authenticate()
    assert auth["authenticated"] is False


@pytest.mark.asyncio
async def test_fetch_patient_bundle(ehr_block):
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = PATIENT_BUNDLE

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    with patch("httpx.AsyncClient", return_value=mock_client):
        result = await ehr_block.process(
            {"resource": "Patient", "patient_id": "pat-1"},
            {"action": "fetch", "resource": "Patient"},
        )

    assert result["status"] == "success"
    event = result["event"]
    assert event["event_type"] == "fhir.patient.fetched"
    assert event["normalized_data"]["count"] == 1


@pytest.mark.asyncio
async def test_execute_envelope(ehr_block):
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = {
        "resourceType": "Patient",
        "id": "solo",
        "name": [{"text": "Solo Patient"}],
    }

    mock_client = AsyncMock()
    mock_client.get = AsyncMock(return_value=mock_response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)

    with patch("httpx.AsyncClient", return_value=mock_client):
        envelope = await ehr_block.execute(
            {"resource": "Patient", "resource_id": "solo"},
            {"action": "fetch", "resource": "Patient"},
        )

    assert envelope["block"] == "medical_ehr_connector"
    assert envelope["status"] == "success"


# ---------- whose records ----------
RESULTS = {"A": [("o1", 7.2), ("o2", 6.9)], "B": [("o9", 11.4)]}
BASE = "https://fhir.test/r4"


def _result(patient, key, value, **more):
    return {"resourceType": "Observation", "id": key, "status": "final", "code": {"text": "HbA1c"}, "subject": {"reference": f"Patient/{patient}"},
            "valueQuantity": {"value": value, "unit": "%"}, **more}


def _bundle(*records, **more):
    return {"resourceType": "Bundle", "type": "searchset", "entry": [{"resource": r} for r in records], **more}


@pytest.fixture
def server(monkeypatch):
    """A FHIR server with two patients. ``answers`` replaces what it says for a path; ``asked`` is what it was asked."""
    asked, answers = [], {}

    def answer(request):
        path, query = request.url.path.removeprefix("/r4/"), dict(request.url.params)
        asked.append((path, query))
        if path in answers:
            return httpx.Response(200, json=answers[path])
        kind, _, key = path.partition("/")
        if kind == "Patient" and key:
            return httpx.Response(200, json={"resourceType": "Patient", "id": key})
        every = [_result(p, k, v) for p, held in RESULTS.items() for k, v in held]
        if key:
            return httpx.Response(200, json=next(r for r in every if r["id"] == key))
        whose = query.get("subject") or query.get("patient") or ""
        return httpx.Response(200, json=_bundle(*(r for r in every if not whose or r["subject"]["reference"].endswith("/" + whose.split("/")[-1]))))

    real = httpx.AsyncClient
    monkeypatch.setattr("app.blocks.medical_ehr_connector.httpx.AsyncClient", lambda **more: real(transport=httpx.MockTransport(answer), **more))
    return SimpleNamespace(asked=asked, answers=answers)


async def _asks(product, request=None):
    out = await MedicalEHRConnectorBlock(config={"fhir_base_url": BASE, "fhir_access_token": "t"}).process(request, product)
    assert out["status"] == "success" or "o9" not in json.dumps(out) and "event" not in out
    return out


def _ids(out):
    return [r["id"] for r in out["event"]["normalized_data"]["resources"]]


OF_A = {"resource": "Observation", "patient_id": "A"}


@pytest.mark.parametrize("product,request_", [
    (OF_A, {"query": {"subject": "Patient/B"}}), (OF_A, {"query": {"subject": "B"}}), (OF_A, {"query": {"patient": "B"}}),
    (OF_A, {"query": {"patient": "A,B"}}), (OF_A, {"query": {"subject:Patient": "B"}}), (OF_A, {"query": {"patient.name": "Saad"}}),
    (OF_A, {"query": {"Subject": "Patient/B"}}), (OF_A, {"query": {"subject": f"{BASE}/Patient/B"}}), (OF_A, {"query": {"subject": "https://other.test/Patient/A"}}),
    (OF_A, {"patient_id": "B"}), (OF_A, {"Patient_ID": "B"}), (OF_A, {"patientId": "B"}), (OF_A, {"resource": "Patient", "id": "B"}), (OF_A, {"resource_type": "Patient"}),
    ({"patient_id": "A"}, {"resource_id": "B"}), ({"patient_id": "A"}, {"query": {"_id": "B"}}),
    ({"resource": "Observation", "query": {"subject": "Patient/A"}}, {"id": "o9"}), ({"resource": "Observation", "query": {"subject": "Patient/A"}}, {"patient_id": "B"}),
    ({"resource_type": "Observation"}, {"resource": "Patient"}), ({"resource": "Observation", "limit": 5}, {"query": {"_count": "1000"}}),
    ({"resource": "Observation", "id": "o1"}, {"query": {"subject": "Patient/B"}}), ({"resource": "Observation", "id": ".."}, None),
])
@pytest.mark.asyncio
async def test_a_request_cannot_ask_for_another_patient_than_the_product_says(server, product, request_):
    assert (await _asks(product, request_))["status"] == "error"
    assert server.asked == [], "it is refused before the server is asked"


@pytest.mark.asyncio
async def test_a_record_asked_for_by_its_id_has_to_be_of_the_patient(server):
    out = await _asks(OF_A, {"id": "o9"})
    assert out["status"] == "error" and "another patient" in out["error"]
    assert _ids(await _asks(OF_A, {"id": "o1"})) == ["o1"]


@pytest.mark.parametrize("request_", [{}, {"patient_id": "A"}, {"query": {"code": "4548-4"}}, {"query": {"patient": "A"}}, {"query": {"subject": f"{BASE}/Patient/A"}}])
@pytest.mark.asyncio
async def test_the_patients_own_records_are_given(server, request_):
    out = await _asks(OF_A, request_)
    assert _ids(out) == ["o1", "o2"] and server.asked[0][1]["subject"] == "Patient/A" and "patient" not in server.asked[0][1]
    assert out["event"]["normalized_data"]["more_on_server"] is False


@pytest.mark.parametrize("path,answer", [
    ("Observation", _bundle(_result("A", "o1", 7.2), _result("B", "o9", 11.4))),
    ("Observation", _bundle({k: v for k, v in _result("A", "o1", 7.2).items() if k != "subject"})),
    ("Observation", _bundle(_result("A", "o1", 7.2, subject={"reference": "https://other.test/Patient/A"}))),
    ("Observation", _bundle(_result("A", "o1", 7.2, subject={"reference": "Group/A"}))),
    ("Observation", _bundle(_result("A", "o1", 7.2), {"resourceType": "Patient", "id": "B"})),  # what a query let come along
    ("Observation", _bundle(_result("A", "o1", 7.2), {"resourceType": "Coverage", "id": "c", "beneficiary": {"reference": "Patient/B"}})),
])
@pytest.mark.asyncio
async def test_an_answer_about_another_patient_is_not_given(server, path, answer):
    server.answers[path] = answer
    out = await _asks(OF_A)
    assert out["status"] == "error" and "nothing of it is given" in out["error"]
    # the same when the query names the patient and nobody else does
    assert (await _asks({"resource": "Observation", "query": {"patient": "A"}}))["status"] == "error"


@pytest.mark.parametrize("kind,asked,answer", [
    ("Patient", {"patient_id": "A"}, {"resourceType": "Patient", "id": "B"}), ("Patient", {"resource_id": "A"}, {"resourceType": "Patient"}),
    ("Patient", {"id": "A"}, _bundle()), ("Observation", {"resource": "Observation", "id": "A"}, _result("A", "o1", 7.2)),
])
@pytest.mark.asyncio
async def test_an_answer_about_another_record_than_asked_is_not_given(server, kind, asked, answer):
    server.answers[f"{kind}/A"] = answer
    out = await _asks(asked)
    assert out["status"] == "error" and "another record" in out["error"]


# ---------- nothing lost in silence ----------
@pytest.mark.asyncio
async def test_a_masked_first_name_loses_no_patient(server):
    """FHIR puts null in a list for a value that is held back; such a patient was left out and only a log said so."""
    server.answers["Patient"] = _bundle({"resourceType": "Patient", "id": "A", "name": [{"family": "Ali", "given": ["Noor"]}]},
                                        {"resourceType": "Patient", "id": "B", "name": [{"family": "Saad", "given": [None, "Lina"], "_given": [{"extension": []}, None]}]})
    held = (await _asks({"resource": "Patient"}))["event"]["normalized_data"]
    assert (held["count"], held["resources"][1]["name"][0]["given"], held["held_back_by_the_server"]) == (2, ["Lina"], ["Patient/B.name[0].given[0]"])
    assert "not_read" not in held


@pytest.mark.asyncio
async def test_what_cannot_be_read_or_is_not_shown_is_named(server, caplog):
    server.answers["Patient"] = _bundle({"resourceType": "Patient", "id": "A", "telecom": [{"value": "555"}]}, {"resourceType": "Patient", "id": "B", "name": "Secret Name"},
                                        {"resourceType": "OperationOutcome"}, total=2)
    held = (await _asks({"resource": "Patient"}))["event"]["normalized_data"]
    assert (held["count"], held["not_read"], held["other_entries"]) == (1, [{"record": "Patient/B", "fields": ["name"]}], {"OperationOutcome": 1})
    assert held["only_in_payload"] == ["telecom"] and held["more_on_server"] is False
    assert "Secret" not in caplog.text


@pytest.mark.parametrize("more,total,further", [
    ({"total": 240, "link": [{"relation": "next", "url": "x"}]}, 240, True), ({"link": [{"relation": "self", "url": "x"}, {"relation": "next", "url": "x"}]}, None, True),
    ({"total": 3}, 3, True), ({"total": 2, "link": [{"relation": "self", "url": "x"}]}, 2, False), ({}, None, False),
])
@pytest.mark.asyncio
async def test_a_page_of_a_longer_list_says_so(server, more, total, further):
    server.answers["Observation"] = _bundle(_result("A", "o1", 7.2), _result("A", "o2", 6.9), **more)
    held = (await _asks(OF_A))["event"]["normalized_data"]
    assert (held["count"], held["total_on_server"], held["more_on_server"], "note" in held) == (2, total, further, further)
