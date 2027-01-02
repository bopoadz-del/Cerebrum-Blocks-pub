"""A product's commission schedule, for the tests: the block holds none of its own."""

import json

SCHEDULE = {
    "version": 1,
    "currency": "USD",
    "schedules": {
        "life_fyc": {
            "description": "Life first-year commission on annualized premium.",
            "line_of_business": "life",
            "transaction_type": "new_business",
            "basis": "annualized_premium",
            "effective_periods": [
                {
                    "effective_from": "2025-01-01",
                    "effective_to": None,
                    "default_level": "standard",
                    "min_rate": 0.50,
                    "max_rate": 1.20,
                    "rates": {
                        "trainee": 0.50,
                        "standard": 0.75,
                        "senior": 0.90,
                        "elite": 1.20,
                    },
                }
            ],
        },
        "pc_new": {
            "description": "Property and casualty new business commission on written premium.",
            "line_of_business": "pc",
            "transaction_type": "new_business",
            "basis": "written_premium",
            "effective_periods": [
                {
                    "effective_from": "2025-01-01",
                    "effective_to": None,
                    "default_level": "producer",
                    "min_rate": 0.08,
                    "max_rate": 0.20,
                    "rates": {
                        "csr": 0.08,
                        "producer": 0.12,
                        "senior_producer": 0.15,
                        "partner": 0.20,
                    },
                }
            ],
        },
        "renewals": {
            "description": "Renewal commission schedules by line and policy year.",
            "basis": "renewal_premium",
            "effective_periods": [
                {
                    "effective_from": "2025-01-01",
                    "effective_to": None,
                    "life": {
                        "default_rate": 0.05,
                        "min_rate": 0.03,
                        "max_rate": 0.10,
                        "year_rates": {"2": 0.10, "3": 0.075, "4+": 0.05},
                    },
                    "pc": {
                        "default_rate": 0.10,
                        "min_rate": 0.08,
                        "max_rate": 0.12,
                        "year_rates": {"2+": 0.10},
                    },
                }
            ],
        },
    },
    "overrides": {
        "description": "Upline override rates paid on the same premium basis as the sale.",
        "basis": "premium",
        "max_levels": 5,
        "hierarchy_levels": {
            "agency_manager": {"life_fyc": 0.05, "pc_new": 0.02, "renewals": 0.015},
            "regional_director": {"life_fyc": 0.025, "pc_new": 0.01, "renewals": 0.005},
            "broker_dealer": {"life_fyc": 0.01, "pc_new": 0.005, "renewals": 0.0025},
        },
    },
    "chargebacks": {
        "life_fyc": {
            "method": "free_look_full_then_pro_rata",
            "free_look_days": 30,
            "window_days": 365,
            "description": "Full chargeback in free-look period, then first-year pro rata.",
        },
        "pc_new": {
            "method": "pro_rata_term",
            "term_days": 365,
            "description": "Pro rata chargeback over the policy term.",
        },
        "renewals": {
            "method": "pro_rata_term",
            "term_days": 365,
            "description": "Pro rata chargeback over the renewal term.",
        },
    },
    "effective_dating": {
        "boundary": "inclusive",
        "date_field_precedence": ["transaction_date", "issue_date", "effective_date"],
        "default_date": "today",
    },
}


def use(monkeypatch, tmp_path, schedule=None, name="schedule.json"):
    """Give the block this schedule as the product's own, named in AGENCY_COMMISSION_FORMULAS_PATH."""
    path = tmp_path / name
    path.write_text(json.dumps(SCHEDULE if schedule is None else schedule), encoding="utf-8")
    monkeypatch.setenv("AGENCY_COMMISSION_FORMULAS_PATH", str(path))
    return path
