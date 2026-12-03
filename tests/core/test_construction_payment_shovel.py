"""Drift test: Store payment_certificate must reproduce Shovel formulas.

The Shovel's commercial hat owns the approved interim-payment formulas in
``app/agents/hats/commercial/formulas/construction_formulas_additions.py``:

* ``interim_payment_to_date`` — cumulative work value, retention with limit,
  materials on site, previously-certified deduction, net due.
* ``calculate_interim_payment`` — period-level gross × retention = net.

This test loads those formulas directly (no Shovel runtime dependencies) and
asserts that the Store's ``ConstructionContainer.payment_certificate`` produces
matching money figures on the same invented inputs.
"""
from __future__ import annotations

import dataclasses
import importlib.util
import sys
import types
from pathlib import Path

import pytest

from app.containers.construction import ConstructionContainer


REPO_ROOT = Path(__file__).resolve().parents[2]
SHOVEL_FORMULAS = (
    REPO_ROOT.parent
    / "the-shovel"
    / "app"
    / "agents"
    / "hats"
    / "commercial"
    / "formulas"
    / "construction_formulas_additions.py"
)


def _load_shovel_formulas():
    """Load the Shovel formula file with a stub formula registry.

    The real ``app.lib.formula_registry`` pulls in the Shovel app stack. We
    only need the arithmetic functions, so we provide a minimal stub for the
    ``@formula`` decorator and ``Param`` dataclass.
    """
    if "app.lib.formula_registry" not in sys.modules:
        fake = types.ModuleType("app.lib.formula_registry")

        @dataclasses.dataclass
        class Param:
            unit: str = "-"
            lo: object = None
            hi: object = None
            label: str = ""
            grade: str = ""
            above_lo: bool = False
            kind: str = ""
            required: object = None
            basis: str = ""
            default_from: object = None
            unit_from: str = ""

        fake.Param = Param
        fake.formula = lambda **meta: (lambda fn: fn)
        sys.modules["app.lib.formula_registry"] = fake

    if not SHOVEL_FORMULAS.exists():
        pytest.skip(f"Shovel formula file not found at {SHOVEL_FORMULAS}")

    spec = importlib.util.spec_from_file_location(
        "shovel_construction_formulas", SHOVEL_FORMULAS
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def container():
    return ConstructionContainer()


@pytest.mark.asyncio
async def test_payment_certificate_matches_interim_payment_to_date(container):
    """Full composition: materials, retention limit, previous certs, net due."""
    shovel = _load_shovel_formulas()
    shovel_out = shovel.interim_payment_to_date(
        work_value_to_date=1_000_000.0,
        retention_percent=10.0,
        previously_certified=200_000.0,
        materials_on_site=50_000.0,
        retention_limit=80_000.0,
    )

    store_out = await container.payment_certificate(
        {},
        {
            "contract_value": 1_000_000.0,
            "work_done_percent": 100.0,
            "previous_certified": 200_000.0,
            "retention_percent": 10.0,
            "advance_payment": 0.0,
            "materials_on_site": 50_000.0,
            "retention_limit": 80_000.0,
        },
    )

    assert store_out["status"] == "success"
    valuation = store_out["valuation"]
    deductions = store_out["deductions"]
    payment = store_out["payment"]

    assert valuation["gross_valuation"] == pytest.approx(1_000_000.0, abs=0.01)
    assert valuation["materials_on_site"] == pytest.approx(50_000.0, abs=0.01)
    assert valuation["total_gross"] == pytest.approx(shovel_out["gross_to_date"], abs=0.01)
    assert deductions["retention_held"] == pytest.approx(shovel_out["retention_to_date"], abs=0.01)
    assert deductions["retention_limit_reached"] is True
    assert payment["net_due_this_period"] == pytest.approx(shovel_out["amount_due"], abs=0.01)


@pytest.mark.asyncio
async def test_payment_certificate_matches_calculate_interim_payment(container):
    """Period-level kernel: gross valuation × retention rate = net payment."""
    shovel = _load_shovel_formulas()
    shovel_out = shovel.calculate_interim_payment(
        gross_valuation=500_000.0,
        retention_percent=10.0,
    )

    store_out = await container.payment_certificate(
        {},
        {
            "gross_valuation": 500_000.0,
            "previous_certified": 0.0,
            "retention_percent": 10.0,
            "advance_payment": 0.0,
        },
    )

    assert store_out["status"] == "success"
    assert store_out["valuation"]["gross_valuation"] == pytest.approx(
        shovel_out["gross_valuation"], abs=0.01
    )
    assert store_out["deductions"]["retention_held"] == pytest.approx(
        shovel_out["retention_amount"], abs=0.01
    )
    assert store_out["payment"]["net_due_this_period"] == pytest.approx(
        shovel_out["net_payment"], abs=0.01
    )


@pytest.mark.asyncio
async def test_payment_certificate_without_limit_or_materials(container):
    """Baseline case: no materials, no retention limit, advance payment zero."""
    shovel = _load_shovel_formulas()
    shovel_out = shovel.interim_payment_to_date(
        work_value_to_date=800_000.0,
        retention_percent=5.0,
        previously_certified=100_000.0,
        materials_on_site=0.0,
        retention_limit=None,
    )

    store_out = await container.payment_certificate(
        {},
        {
            "contract_value": 800_000.0,
            "work_done_percent": 100.0,
            "previous_certified": 100_000.0,
            "retention_percent": 5.0,
            "advance_payment": 0.0,
        },
    )

    assert store_out["status"] == "success"
    assert store_out["deductions"]["retention_held"] == pytest.approx(
        shovel_out["retention_to_date"], abs=0.01
    )
    assert store_out["deductions"]["retention_limit_reached"] is False
    assert store_out["payment"]["net_due_this_period"] == pytest.approx(
        shovel_out["amount_due"], abs=0.01
    )
