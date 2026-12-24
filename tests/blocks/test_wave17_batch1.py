"""Hospital records as they are sent (camelCase), and commissions in several currencies."""

from app.blocks.agency_commission_engine import AgencyCommissionEngineBlock
from app.core.connector_events import Observation, Patient


def test_fhir_camelcase_payloads_validate():
    patient = Patient.model_validate(
        {
            "resourceType": "Patient",
            "id": "pat-1",
            "name": [{"family": "Doe", "given": ["Jane"]}],
            "birthDate": "1990-01-01",
            "gender": "female",
        }
    )
    assert patient.birth_date == "1990-01-01"

    obs = Observation.model_validate(
        {
            "resourceType": "Observation",
            "id": "obs-1",
            "status": "final",
            "code": {"text": "Heart rate"},
            "effectiveDateTime": "2026-09-17T10:00:00Z",
            "valueQuantity": {"value": 72, "unit": "beats/min"},
        }
    )
    assert obs.effective_date_time == "2026-09-17T10:00:00Z"


def test_commission_currency_resolution_order():
    block = AgencyCommissionEngineBlock()
    assert block._currency({"currency": "eur"}) == "EUR"
    assert block._currency({"policy": {"currency": "gbp"}}) == "GBP"
    # Request-level currency wins over the policy-level one.
    assert (
        block._currency({"currency": "usd", "policy": {"currency": "gbp"}})
        == "USD"
    )
    assert block._currency({}) is None  # nobody said one, and the built-in schedule is nobody's contract
