"""Tests for the deterministic agency commission engine."""

import pytest

from app.blocks.agency_commission_engine import AgencyCommissionEngineBlock
from tests import commission_schedule


@pytest.fixture(autouse=True)
def _the_products_schedule(monkeypatch, tmp_path):
    commission_schedule.use(monkeypatch, tmp_path)


@pytest.mark.asyncio
async def test_calculate_life_fyc_with_hierarchy_overrides():
    block = AgencyCommissionEngineBlock()

    out = await block.process(
        {
            "operation": "calculate",
            "product_type": "life_fyc",
            "premium": 10000,
            "issue_date": "2026-01-15",
            "agent_level": "senior",
            "hierarchy": [
                {"agent_id": "mgr-1", "level": "agency_manager"},
                {"agent_id": "rd-1", "level": "regional_director"},
            ],
        }
    )

    assert out["status"] == "success"
    assert out["schedule_key"] == "life_fyc"
    assert out["base_commission"]["rate_pct"] == 90.0
    assert out["base_commission"]["amount"] == 9000.0
    assert out["override_total"] == 750.0
    assert out["total_commission"] == 9750.0
    assert out["net_commission"] == 9750.0


@pytest.mark.asyncio
async def test_apply_chargeback_prorates_pc_commission():
    block = AgencyCommissionEngineBlock()

    out = await block.process(
        {
            "operation": "apply_chargeback",
            "product_type": "pc_new",
            "original_commission": 1200,
            "effective_date": "2026-01-01",
            "cancellation_date": "2026-01-26",
            "term_days": 100,
        }
    )

    assert out["status"] == "success"
    assert out["schedule_key"] == "pc_new"
    assert out["days_in_force"] == 25
    assert out["chargeback_rate_pct"] == 75.0
    assert out["chargeback_amount"] == 900.0
    assert out["net_commission_after_chargeback"] == 300.0


@pytest.mark.asyncio
async def test_preview_override_calculates_upline_amounts():
    block = AgencyCommissionEngineBlock()

    out = await block.process(
        {
            "operation": "preview_override",
            "product_type": "pc_new",
            "premium": 5000,
            "issue_date": "2026-02-01",
            "hierarchy": [
                {"agent_id": "mgr-1", "level": "agency_manager"},
                {"agent_id": "rd-1", "level": "regional_director"},
                {"agent_id": "bd-1", "level": "broker_dealer"},
            ],
        }
    )

    assert out["status"] == "success"
    assert out["schedule_key"] == "pc_new"
    assert out["override_total"] == 175.0
    assert [row["amount"] for row in out["overrides"]] == [100.0, 50.0, 25.0]
    assert [row["rate_pct"] for row in out["overrides"]] == [2.0, 1.0, 0.5]


WORLDS = [
    ({"operation": "calculate", "product_type": "life_fyc", "premium": 10000, "issue_date": "2026-01-15", "agent_level": "senior"}, {}),
    ({"operation": "preview_override", "product_type": "pc_new", "premium": 5000, "issue_date": "2026-02-01",
      "hierarchy": [{"agent_id": "mgr-1", "level": "agency_manager"}]}, {"commission_rate": 0.12}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("ask, beside", WORLDS)
async def test_no_commission_is_computed_without_a_supplied_schedule(monkeypatch, ask, beside):
    monkeypatch.delenv("AGENCY_COMMISSION_FORMULAS_PATH")
    out = await AgencyCommissionEngineBlock().process(ask, beside)
    assert out["status"] == "error" and out["error"].startswith("no commission schedule"), out
    assert not {"total_commission", "override_total", "base_commission"} & set(out)


@pytest.mark.asyncio
@pytest.mark.parametrize("ask, beside", WORLDS)
@pytest.mark.parametrize("schedule", [{}, {"schedules": {}}, ["life_fyc"]])
async def test_a_schedule_that_names_no_schedules_computes_nothing(monkeypatch, tmp_path, ask, beside, schedule):
    commission_schedule.use(monkeypatch, tmp_path, schedule, name="empty.json")
    out = await AgencyCommissionEngineBlock().process(ask, beside)
    assert out["status"] == "error" and "names no schedules" in out["error"], out


def test_the_card_imports_only_what_the_code_imports():
    import ast
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    tree = ast.parse((root / "app/blocks/agency_commission_engine.py").read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    card = json.loads((root / "block_registry/agency_commission_engine/block.json").read_text(encoding="utf-8"))
    assert set(card["permissions"]["imports"]) <= imported, set(card["permissions"]["imports"]) - imported
