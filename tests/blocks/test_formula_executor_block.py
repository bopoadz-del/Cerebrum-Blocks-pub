"""formula_executor: named formulas that refuse what they cannot run.

Every figure expected here was worked by hand from the formula's own definition; none was copied from an answer.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from app.blocks.formula_executor import FormulaExecutorBlock
from block_registry.formula_executor.kformulas import calculate, describe, list_formulas

FOLDER = Path(__file__).resolve().parents[2] / "block_registry" / "formula_executor"

_NO_SILICA = {"microsilica_kg_m3": 0, "microsilica_price_per_kg": 0}
_LINE = {"quantity": "120 m3", "daily_output": "12 m3/crew-day", "plant_fraction_of_labour": 0.1}

#: formula, inputs, the figures worked by hand, the units some of them must carry
HAND = [
    ("arithmetic_step", {"operator": "multiply", "a": "74 kg/m", "b": "8 m"}, {"result": 592}, {"result": "kg"}),
    ("arithmetic_step", {"operator": "divide", "a": "1250 m3", "b": "50 m3/day"}, {"result": 25}, {"result": "day"}),
    ("backfill_volume", {"excavation_bank_m3": 200, "structure_volume_m3": 80, "swell_factor": "15%"},
     {"void_volume_m3": 120, "loose_backfill_needed_m3": 138}, {"void_volume_m3": "m3"}),
    ("backfill_volume", {"excavation_bank_m3": 75, "structure_volume_m3": 75}, {"void_volume_m3": 0}, {}),
    ("break_even_point", {"fixed_costs": "12000 EUR", "price_per_unit": 50, "variable_cost_per_unit": 30},
     {"contribution_per_unit": 20, "break_even_units": 600, "break_even_revenue": 30000}, {"break_even_revenue": "EUR"}),
    ("break_even_point", {"fixed_costs": 10000, "price_per_unit": 45, "variable_cost_per_unit": 30},
     {"units_to_cover_fixed_costs": 667}, {"break_even_revenue": "currency"}),
    ("calculate_evm", {"bac": 1000000, "pv": 500000, "ev": 450000, "ac": "480000 USD"},
     {"SPI": 0.9, "CPI": 0.938, "EAC": 1066666.67, "VAC": -66666.67, "CV": -30000, "SV": -50000}, {"EAC": "USD", "CV": "USD"}),
    ("calculate_evm", {"bcws": 200, "bcwp": 220, "acwp": 200}, {"SPI": 1.1, "CPI": 1.1, "CV": 20, "SV": 20, "EAC": None}, {}),
    ("calculate_interim_payment", {"gross_valuation": 250000, "retention_percent": 10}, {"retention_amount": 25000, "net_payment": 225000}, {}),
    ("calculate_interim_payment", {"gross_valuation": "80,000", "retention_percent": "5%"}, {"net_payment": 76000}, {}),
    ("calculate_payment", {"claimed_amount": 120000, "certified_amount": 100000, "retention_rate": 0.05,
                           "cumulative_previous_certified": 300000, "contract_value": 1000000},
     {"retention_held": 5000, "net_payment_due": 95000, "cumulative_certified": 400000, "percent_complete": 40, "disputed_amount": 20000}, {}),
    ("calculate_payment", {"claimed_amount": 50000, "certified_amount": 50000, "retention_rate": 0}, {"net_payment_due": 50000}, {}),
    ("calendar_date_step", {"start_date": date(2041, 3, 10), "amount": 30, "period_unit": "day"}, {"result_date": "2041-04-09"}, {}),
    ("calendar_date_step", {"start_date": "2044-01-31", "amount": 1, "period_unit": "month"}, {"result_date": "2044-02-29"}, {}),
    ("calendar_date_step", {"start_date": "2041-01-01", "end_date": "2041-12-31"}, {"elapsed_days": 364, "elapsed_weeks": 52}, {"elapsed_days": "d"}),
    ("concrete_mix_proportions", {"wet_volume": 10, "cement_parts": 1, "sand_parts": 2, "aggregate_parts": 4, "waste_percent": 0},
     {"dry_volume": 15.4, "cement_volume": 2.2, "sand_volume": 4.4, "aggregate_volume": 8.8}, {"cement_volume": "m3"}),
    ("concrete_mix_proportions", {"wet_volume": 7, "cement_parts": 1, "sand_parts": 1.5, "aggregate_parts": 3,
                                  "dry_volume_factor": 1.5, "waste_percent": 10},
     {"dry_volume": 11.55, "cement_volume": 2.1, "sand_volume": 3.15, "aggregate_volume": 6.3}, {}),
    ("concrete_volume", {"length_m": "20 ft", "width_m": 8, "thickness_m": "200 mm"}, {"volume_m3": 9.754}, {"volume_m3": "m3"}),
    ("concrete_volume", {"shape": "trapezoidal", "top_width_m": 2, "bottom_width_m": 1, "depth_m": 0.5, "length_m": 10, "waste_percent": 5},
     {"net_volume_m3": 7.5, "volume_with_waste_m3": 7.875}, {}),
    ("concrete_volume", {"diameter_m": 0.6, "height_m": 12, "quantity": 4}, {"volume_m3": 13.572}, {}),
    ("cost_buildup_concrete", {**_NO_SILICA, "quantity_m3": 100, "cement_kg_m3": 350, "cement_price_per_t": 100, "aggregate_kg_m3": 2000,
                               "aggregate_price_per_t": 20, "water_l_m3": 160, "water_price_per_m3": 5, "plasticizer_lit_m3": 2,
                               "plasticizer_price_per_lit": 3, "plant_cost_per_m3": 10, "labour_cost_per_m3": 20, "erection_per_m3": 5,
                               "power_per_m3": 1, "indirect_per_m3": 2.2, "indirect_percent": 10, "margin_percent": 20,
                               "waste_percent": 0, "currency": "OMR"},
     {"material_cost_per_m3": 81.8, "direct_cost_per_m3": 120, "selling_price_per_m3": 165, "total_project_value": 16500},
     {"selling_price_per_m3": "OMR/m3", "total_project_value": "OMR"}),
    ("cost_buildup_concrete", {**_NO_SILICA, "quantity_m3": 2, "cement_kg_m3": 300, "cement_price_per_t": 100, "aggregate_price_per_t": 10,
                               "water_price_per_m3": 0, "plasticizer_lit_m3": 0, "plasticizer_price_per_lit": 0, "plant_cost_per_m3": 0,
                               "labour_cost_per_m3": 0, "erection_per_m3": 0, "power_per_m3": 0, "indirect_per_m3": 0,
                               "indirect_percent": 0, "margin_percent": 0, "waste_percent": 10},
     {"material_cost_per_m3": 48.39, "direct_cost_per_m3": 53.23, "selling_price_per_m3": 53.23, "total_project_value": 106.46}, {}),
    # 60/10 + 1 x 14 + 1 x 20 + 200/10 = 60; x 1.1 / 0.9 = 73.33. A day is 10 hours and a week 7 days, as given.
    ("cost_buildup_formwork", {"area_m2": 500, "shuttering_supply_per_m2": 60, "shuttering_uses": 10, "scaffolding_per_m2_day": "7 QAR/m2/week",
                               "cycle_days": "2 weeks", "labour_mhr_m2": "0.1 day/m2", "labour_rate_per_hr": "200 QAR/day",
                               "crane_rate_per_hr": 200, "crane_output_m2_hr": "100 m2/day", "indirect_percent": 10, "margin_percent": 10,
                               "hours_per_day": 10, "days_per_week": 7},
     {"material_per_m2": 20, "labour_per_m2": 20, "selling_price_per_m2": 73.33, "total_for_area": 36666.67}, {"selling_price_per_m2": "QAR/m2"}),
    ("cost_buildup_formwork", {"area_m2": 100, "shuttering_supply_per_m2": 50, "shuttering_uses": 5, "scaffolding_per_m2_day": 0.5,
                               "cycle_days": 7, "labour_mhr_m2": 0.5, "labour_rate_per_hr": 20, "crane_rate_per_hr": 100,
                               "crane_output_m2_hr": 20, "indirect_percent": 0, "margin_percent": 5},
     {"selling_price_per_m2": 30, "total_for_area": 3000}, {}),
    ("cost_buildup_rebar", {"quantity_kg": "2 t", "material_price_per_t": 3000, "labour_mhr_t": 20, "labour_rate_per_hr": 10, "crane_hr_t": 0.5,
                            "crane_rate_per_hr": 300, "waste_percent": 5, "indirect_percent": 10, "margin_percent": 23},
     {"material_per_t": 3150, "labour_per_t": 200, "equipment_per_t": 150, "selling_price_per_t": 5000, "total_project_value": 10000}, {}),
    ("cost_buildup_rebar", {"quantity_kg": 500, "material_price_per_t": 2000, "labour_mhr_t": 10, "labour_rate_per_hr": 10, "crane_hr_t": 0,
                            "crane_rate_per_hr": 0, "waste_percent": 0, "indirect_percent": 0, "margin_percent": 0},
     {"selling_price_per_t": 2100, "total_project_value": 1050}, {}),
    ("cost_per_area", {"total_cost": 5000, "area": 1000, "area_unit": "ft2"}, {"cost_per_area": 5}, {"cost_per_area": "currency/ft2"}),
    ("cost_per_area", {"total_cost": "2.5 million USD", "area": "1000 ft2", "area_unit": "ft2"}, {"cost_per_area": 26909.78},
     {"cost_per_area": "USD/m2"}),
    ("cost_plus_additions", {"cost": 1000000, "rates_percent": [10, 5], "basis": "compounding"},
     {"price": 1155000, "markup_amount": 155000, "price_other_basis": 1150000}, {}),
    ("cost_plus_additions", {"cost": 80000, "rates_percent": ["8%", 4, 3], "basis": "on_cost"}, {"price": 92000, "price_other_basis": 92551.68}, {}),
    ("crane_cost_estimate", {"num_cranes": 2, "duration_months": 6, "dry_hire_rate_per_month": "30000 AED/month", "include_operator": "yes",
                             "operator_rate_per_month": 5000, "include_riggers": False, "mobilization_per_crane": 5000,
                             "demobilization_per_crane": 4000, "remote_area_factor": "25%"},
     {"per_crane_monthly": 43750, "total_project_cost": 525000, "grand_total": 543000}, {"grand_total": "AED"}),
    ("crane_cost_estimate", {"num_cranes": 1, "duration_months": 1, "dry_hire_rate_per_month": 1000, "include_operator": "no",
                             "include_riggers": "no", "mobilization_per_crane": 0, "demobilization_per_crane": 0, "remote_area_factor": 1},
     {"grand_total": 1000}, {}),
    ("cut_fill_balance", {"cut_volume_m3": 1000, "fill_volume_m3": 600, "bulking_factor": 1.25}, {"balance_bank_m3": 400, "haul_loose_m3": 500}, {}),
    ("cut_fill_balance", {"cut_volume_m3": 500, "fill_volume_m3": 800, "bulking_factor": 1.2}, {"balance_bank_m3": -300, "haul_loose_m3": 360}, {}),
    ("diaphragm_wall_panel_volume", {"panel_length": 6, "wall_thickness": 1, "excavation_depth": 30, "panel_count": 4},
     {"total_volume_m3": 720, "volume_with_waste_m3": 792}, {"total_volume_m3": "m3"}),
    ("diaphragm_wall_panel_volume", {"panel_length": 2.5, "wall_thickness": "800 mm", "excavation_depth": 20}, {"volume_with_waste_m3": 44}, {}),
    ("excavation_volume", {"length_m": 10, "width_m": 2, "depth_m": 1.5, "bulking_factor": 1.25}, {"bank_volume_m3": 30, "loose_volume_m3": 37.5}, {}),
    ("excavation_volume", {"length_m": 5, "width_m": 3, "depth_m": "250 cm"}, {"bank_volume_m3": 37.5}, {}),
    ("interim_payment_to_date", {"work_value_to_date": 1000000, "retention_percent": 5, "previously_certified": 600000, "materials_on_site": 50000},
     {"gross_to_date": 1050000, "retention_to_date": 50000, "amount_due": 400000}, {}),
    ("interim_payment_to_date", {"work_value_to_date": 2000000, "retention_percent": 10, "previously_certified": 1500000, "retention_limit": 150000},
     {"retention_to_date": 150000, "net_to_date": 1850000, "amount_due": 350000}, {}),
    ("interior_finishes_takeoff", {"floor_area_m2": 100, "perimeter_m": 80, "room_count": 5, "floor_to_ceiling_m": 3, "door_width_m": 0.9,
                                   "door_height_m": 2.1, "doors_per_room": 1, "shared_wall_fraction": "50%", "window_deduction_m2": 10.55},
     {"gross_wall_face_m2": 240, "door_deduction_m2": 9.45, "wall_paint_m2": 220, "blockwork_m2": 110, "skirting_m": 75.5}, {"skirting_m": "m"}),
    ("interior_finishes_takeoff", {"floor_area_m2": 12, "perimeter_m": 14, "room_count": 1, "floor_to_ceiling_m": 2.5, "doors_per_room": 0,
                                   "shared_wall_fraction": 1, "window_deduction_m2": 1.5}, {"wall_paint_m2": 33.5, "skirting_m": 14}, {}),
    ("labour_productivity_report_line", {"budget_hours": 1000, "budget_quantity": 800, "quantity_to_date": "400 m2", "hours_this_period": 450,
                                         "forecast_quantity": 800, "forecast_target_manhours_per_unit": 1.1},
     {"budget_manhours_per_unit": 1.25, "variance_to_date": 50, "productivity_factor_to_date": 0.9, "percent_complete_to_date": 50,
      "forecast_manhours": 880}, {"quantity_this_period": "m2", "variance_to_date": "man-hour"}),
    ("labour_productivity_report_line", {"budget_manhours_per_unit": 2, "quantity_to_date": 300, "quantity_to_date_previous": 200,
                                         "hours_this_period": 260, "hours_to_date_previous": 380, "forecast_quantity": 600},
     {"variance_this_period": -60, "productivity_factor_this_period": 1.3, "variance_to_date": -40}, {}),
    ("leed_points_estimate", {"points": 62}, {"certification_level": "Gold"}, {}),
    ("leed_points_estimate", {"points": 39}, {"certification_level": "Not certified"}, {}),
    ("material_consumption", {"quantity_of_work": 100, "output_per_unit": 8, "waste_percent": 5}, {"material_required": 13.125}, {}),
    ("material_consumption", {"quantity_of_work": 90, "output_per_unit": 4.5, "waste_percent": 0}, {"material_required": 20}, {}),
    ("material_stock_reconciliation", {"opening_stock": "50 t", "receipts": "450 t", "closing_stock": "100 t", "accounted_for": "380 t",
                                       "allowed_wastage_percent": 4},
     {"consumption": 400, "wastage": 20, "wastage_percent": 5.263158, "excess_wastage_percent": 1.263158}, {"wastage": "t"}),
    ("material_stock_reconciliation", {"opening_stock": 0, "receipts": 1000, "closing_stock": 200, "accounted_for": 780}, {"wastage_percent": 2.564103}, {}),
    ("material_wastage_percent", {"theoretical_production": 515, "agreed_production": 500}, {"difference": 15, "wastage_percent": 3}, {}),
    ("material_wastage_percent", {"theoretical_production": 1240, "agreed_production": 1200}, {"wastage_percent": 3.333333}, {}),
    # (500 + 100) x 10 people x 6 months = 36,000; 20,000 + 5,000 once
    ("mobilization_cost_estimate", {"num_personnel": 10, "duration_months": 6, "include_offices": False, "include_safety_medical": "no",
                                    "include_it": False, "include_warehouse_equipment": False, "camp_rate_per_person_month": 500,
                                    "camp_setup_cost": 20000, "transport_rate_per_person_month": 100, "demobilization_cost": 5000,
                                    "remote_area_factor": 1}, {"total_recurring": 36000, "total_fixed": 25000, "grand_total": 61000}, {}),
    # 380 x 5 x 2 x 1.2 = 4,560; (1000 + 2000 + 300 + 4000 + 700 + 5 x 20 x 2) x 1.2 = 9,840
    ("mobilization_cost_estimate", {"num_personnel": 5, "duration_months": 2, "office_rate_per_person_month": 100, "camp_rate_per_person_month": 200,
                                    "transport_rate_per_person_month": 50, "safety_medical_rate_per_person_month": 30, "it_rate_per_person_month": 20,
                                    "office_setup_cost": 1000, "camp_setup_cost": 2000, "safety_setup_cost": 300, "warehouse_equipment_cost": 4000,
                                    "demobilization_cost": 700, "remote_area_factor": 1.2},
     {"total_recurring": 4560, "total_fixed": 9840, "grand_total": 14400}, {}),
    ("pe_unit_convert", {"value": 100, "from_unit": "ft2", "to_unit": "m2"}, {"value_out": 9.290304}, {"value_out": "m2"}),
    ("pe_unit_convert", {"value": 5, "from_unit": "degC", "to_unit": "degF"}, {"value_out": 41}, {}),
    ("pe_unit_convert", {"value": 400, "from_unit": "man-hours", "to_unit": "days", "crew_size": 5, "hours_per_day": 8}, {"value_out": 10}, {}),
    ("productivity_rate", {"output_quantity": "120 m2", "labor_hours": "5 man-days", "crew_size": 4, "hours_per_day": 8},
     {"rate_per_worker_hour": 3, "crew_hours": 10, "rate_per_crew_hour": 12}, {"rate_per_crew_hour": "m2/crew-hour"}),
    ("productivity_rate", {"output_quantity": 50, "labor_hours": 20}, {"rate_per_hour": 2.5}, {}),
    # 1000/200 = 5 bars a metre, 500 m each way; pi/4 x 0.012^2 x 7850 = 0.88781 kg/m
    ("rebar_by_area", {"area_m2": 100, "spacing_mm": 200, "bar_diameter_mm": 12, "both_ways": True},
     {"total_bar_length_m": 1000, "total_mass_kg": 887.81}, {}),
    ("rebar_by_area", {"area_m2": 50, "spacing_mm": "25 cm", "bar_diameter_mm": 10, "both_ways": "no"},
     {"total_bar_length_m": 200, "total_mass_kg": 123.31}, {}),
    ("rebar_weight", {"bar_diameter_mm": 16, "total_length_m": 100}, {"total_mass_kg": 157.83}, {"total_mass_kg": "kg"}),
    ("rebar_weight", {"bar_diameter_mm": 20, "total_mass_t": 1, "quantity": 10}, {"metres_run": 405.49, "length_per_bar_m": 40.55}, {"metres_run": "m"}),
    ("resource_line_cost", {**_LINE, "day_rate": "800 SAR per day", "material_rate_per_unit": "45 SAR/m3"},
     {"crew_days": 10, "labour_cost": 8000, "plant_cost": 800, "material_cost": 5400, "total_cost": 14200}, {"total_cost": "SAR", "quantity": "m3"}),
    ("resource_line_cost", {"quantity": 50, "daily_output": 10, "day_rate": 300, "plant_fraction_of_labour": 0},
     {"total_cost": 1500, "total_is_partial": True}, {}),
    ("roi_calculator", {"gain": 120, "cost": 100}, {"net_profit": 20, "roi_percent": 20}, {"net_profit": "currency"}),
    ("roi_calculator", {"gain": 80, "cost": 100}, {"roi_percent": -20}, {}),
    ("tolerance_check", {"measured": 10.4, "specified": 10, "tolerance_plus": 0.5}, {"within_tolerance": True, "margin": 0.1}, {}),
    ("tolerance_check", {"measured": 9.3, "specified": 10, "tolerance_plus": 0.5, "tolerance_minus": 0.6}, {"within_tolerance": False, "margin": -0.1}, {}),
    ("unit_cost_total", {"quantity": "9.754 m3", "unit_rate": "120 EUR/m3"}, {"total_cost": 1170.48}, {"total_cost": "EUR"}),
    ("unit_cost_total", {"quantity": Decimal("3.5"), "unit_rate": Decimal("10.10")}, {"total_cost": 35.35}, {"total_cost": "currency"}),
]


@pytest.mark.parametrize("name,inputs,figures,units", HAND, ids=[f"{h[0]}-{i}" for i, h in enumerate(HAND)])
def test_the_figures_are_the_ones_worked_by_hand(name, inputs, figures, units):
    out = calculate(name, inputs)
    assert out["status"] == "success", out
    for key, figure in figures.items():
        got = out["result"][key]
        assert got == (pytest.approx(figure, rel=1e-6) if isinstance(figure, (int, float)) and not isinstance(figure, bool) else figure), key
    assert {k: out["units"].get(k) for k in units} == units


def test_every_formula_held_is_worked_by_hand_at_least_twice():
    held = list_formulas()["formula_library"]
    assert len(held) == 34
    assert not [n for n in held if sum(1 for h in HAND if h[0] == n) < 2]


# ── what is refused ─────────────────────────────────────────────────────────

_BAD = {"number": [True, "abc", [1, 2], 10 ** 40, float("nan")], "integer": [True, "abc", 1.5, -10 ** 9],
        "series": [[], ["x"], True], "flag": ["perhaps", 7], "text": [5, ["x"]]}


@pytest.mark.parametrize("name", list(dict.fromkeys(h[0] for h in HAND)))
def test_every_formula_refuses_nothing_spaces_wrong_types_and_figures_out_of_range(name):
    inputs = next(h[1] for h in HAND if h[0] == name)
    for nothing in ({}, None, {k: "   " for k in inputs}, dict.fromkeys(inputs)):
        out = calculate(name, nothing)
        assert out["status"] == "error" and "not given" in out["error"], (nothing, out)
    takes = describe(name)["inputs"]
    for key in [k for k in inputs if k in takes]:
        for value in _BAD[takes[key]["type"]]:
            out = calculate(name, {**inputs, key: value})
            assert out["status"] == "error" and out["error"].strip(), (key, value, out)
            assert not {"result", "execution_result"} & set(out)


@pytest.mark.parametrize("given", ["", "   ", None, 12345, ["concrete_volume"], {}])
def test_no_name_is_refused_and_is_not_answered_with_the_list(given):
    out = calculate(given, {"length_m": 1})
    assert out["status"] == "error" and "formula_library" not in out


@pytest.mark.parametrize("asked,offered", [("concrete_volum", "concrete_volume"), ("volume of an excavation", "excavation_volume"),
                                           ("rebar wieght", "rebar_weight")])
def test_an_unknown_name_is_refused_with_the_nearest_names_and_nothing_is_run(asked, offered):
    out = calculate(asked, {"length_m": 10, "width_m": 8, "thickness_m": 0.2})
    assert out["status"] == "error" and offered in out["nearest"] and offered in out["error"]


_STOCK = {"opening_stock": "100 t", "receipts": "5000 kg", "closing_stock": 10, "accounted_for": 80}


@pytest.mark.parametrize("name,inputs,says", [
    ("concrete_volume", {"length_m": "20 kg", "width_m": 8, "thickness_m": 0.2}, "length (length_m) is '20 kg'"),
    ("concrete_volume", {"length_m": 10, "width_m": 8, "thickness_m": 300}, "outside 0 to 50 m; if the figure is in mm"),
    ("concrete_volume", {"length_m": 10, "width_m": 8, "thickness_m": 0.2, "lenght": 3}, "takes no lenght"),
    ("concrete_volume", {"length_m": 10, "width_m": 8, "thickness_m": 0.2, "waste_factor": 1.05}, "give waste_percent"),
    ("concrete_volume", {"length_m": 10, "width_m": 8, "thickness_m": 0.2, "shape": "pyramid"}, "not a shape"),
    ("unit_cost_total", {"quantity": 3, "unit_rate": "5000 bags"}, "an amount of money"),
    ("unit_cost_total", {"quantity": 3, "unit_rate": "5000 ABC"}, "an amount of money"),
    ("unit_cost_total", {"quantity": "120 m3", "unit_rate": "350 SAR/m2"}, "not one it takes"),
    ("unit_cost_total", {"quantity": 3, "unit_rate": 5, "currency": "coins"}, "three-letter code"),
    ("roi_calculator", {"gain": "100 SAR", "cost": "50 USD"}, "no exchange rate"),
    ("material_stock_reconciliation", _STOCK, "different units"),
    ("resource_line_cost", {**_LINE, "daily_output": "12 m2/day", "day_rate": 800}, "different units"),
    ("resource_line_cost", {**_LINE, "daily_output": "12 m3/h", "day_rate": 800}, "per another time"),
    ("resource_line_cost", {**_LINE, "day_rate": "100 SAR/h"}, "give also working hours per day"),
    ("resource_line_cost", {**_LINE, "day_rate": "100 SAR/h", "hours_per_day": 30}, "outside 1 to 24 h"),
    ("arithmetic_step", {"operator": "add", "a": "5 m", "b": "3 kg"}, "not the same kind"),
    ("arithmetic_step", {"operator": "divide", "a": 5, "b": 0}, "division by zero"),
    ("arithmetic_step", {"operator": "power", "a": 5, "b": 2}, "operator must be one of"),
    ("arithmetic_step", {"operator": "add", "a": "5 m", "a_unit": "mm", "b": 3}, "written in m and its unit is given as mm"),
    ("cost_per_area", {"total_cost": 5, "area": 5, "area_unit": "kg"}, "a unit like m2"),
    ("calendar_date_step", {"start_date": "31/01/2041", "amount": 1, "period_unit": "day"}, "year-month-day"),
    ("labour_productivity_report_line", {"quantity_to_date": 5, "hours_this_period": 3, "forecast_quantity": 10, "budget_hours": 0,
                                         "budget_quantity": 5}, "divide by zero"),
    ("pe_unit_convert", {"value": 800, "from_unit": "SAR/man-day", "to_unit": "SAR/h", "hours_per_day": 8}, "arithmetic_step"),
])
def test_the_refusal_says_what_is_wrong(name, inputs, says):
    out = calculate(name, inputs)
    assert out["status"] == "error" and says in out["error"], out


@pytest.mark.parametrize("rate,given,labour", [("100 SAR/h", {"hours_per_day": 8}, 8000), ("4800 SAR/week", {"days_per_week": 6}, 8000),
                                               ("800 SAR/man-day", {}, 8000), ("50 SAR/h", {"hours_per_day": 10}, 5000)])
def test_a_rate_per_another_time_is_worked_on_the_hours_and_days_given(rate, given, labour):
    assert calculate("resource_line_cost", {**_LINE, "day_rate": rate, **given})["result"]["labour_cost"] == labour


def test_what_the_run_used_is_listed():
    out = calculate("rebar_weight", {"bar_diameter_mm": 16, "total_length_m": 100})
    assert out["defaults_used"] == {"density_kg_m3": 7850.0}
    out = calculate("diaphragm_wall_panel_volume", {"panel_length": 6, "wall_thickness": 1, "excavation_depth": 30, "panel_count": 1})
    assert [(a["name"], a["value"]) for a in out["assumptions"]] == [("waste_factor", 1.1)] and "no source" in out["assumptions"][0]["meaning"]
    out = calculate("concrete_volume", {"length_m": "20 ft", "width_m": 8, "thickness_m": 0.2})
    assert [(c["parameter"], c["value_out"]) for c in out["conversions"]] == [("length_m", 6.096)]


def test_no_currency_is_assumed():
    out = calculate("unit_cost_total", {"quantity": 2, "unit_rate": 5})
    assert out["currency"] is None and "no currency" in out["note"]


def test_the_inputs_given_are_left_as_they_were():
    given = {"rates_percent": ["10%", 5], "cost": " 100 AED ", "basis": "on_cost"}
    before = json.dumps(given)
    assert calculate("cost_plus_additions", given)["execution_result"] == 115
    assert json.dumps(given) == before


# ── chains: the figure of one is the input of the next, and a step undone and done again holds ─

@pytest.mark.parametrize("length,thickness,rate,total", [(12, "250 mm", "110 EUR/m3", 2772.0), (20, "0.3 m", "95 EUR/m3", 4788.0)])
def test_a_slab_from_its_sizes_to_its_price_and_back(length, thickness, rate, total):
    # 12 x 8 x 0.25 = 24 m3, +5% = 25.2, x 110 = 2772; 20 x 8 x 0.3 = 48, +5% = 50.4, x 95 = 4788
    sizes = {"length_m": length, "width_m": 8, "thickness_m": thickness, "waste_percent": 5}
    volume = calculate("concrete_volume", sizes)["result"]["volume_m3"]
    cost = calculate("unit_cost_total", {"quantity": f"{volume} m3", "unit_rate": rate})
    assert (cost["execution_result"], cost["unit"]) == (pytest.approx(total), "EUR")
    less = calculate("arithmetic_step", {"operator": "subtract", "a": f"{cost['execution_result']} EUR", "b": "500 EUR"})
    again = calculate("arithmetic_step", {"operator": "add", "a": f"{less['execution_result']} {less['unit']}", "b": "500 EUR"})
    assert (again["execution_result"], again["unit"]) == (pytest.approx(total), "EUR")
    back = calculate("arithmetic_step", {"operator": "divide", "a": f"{total} EUR", "b": f"{volume} m3"})
    assert (back["execution_result"], back["unit"]) == (float(rate.split()[0]), "EUR/m3")


# ── the names it answered to before ─────────────────────────────────────────

@pytest.mark.parametrize("name,inputs,answer", [
    ("concrete_volume_slab", {"length_m": 10, "width_m": 8, "thickness_m": 0.2}, 16.0),
    ("concrete_volume_slab", {"length_m": 5, "width_m": 4, "thickness_m": 0.15}, 3.0),
    ("concrete_volume_column", {"width_m": 0.5, "depth_m": 0.4, "height_m": 3, "count": 6}, 3.6),
    ("concrete_volume_column", {"width_m": 1, "depth_m": 0.25, "height_m": 4}, 1.0),
    ("rebar_weight", {"diameter_mm": 16, "length_m": 100}, 157.83),
    ("rebar_weight", {"diameter_mm": 10, "length_m": 200}, 123.31),
    ("earned_value", {"bac": 1000000, "pv": 500000, "ev": 450000, "ac": 480000}, {"spi": 0.9, "cpi": 0.938, "eac": 1066666.67, "vac": -66666.67}),
    ("earned_value", {"bac": 1000, "pv": 200, "ev": 220, "ac": 200}, {"spi": 1.1, "cpi": 1.1, "eac": 909.09, "vac": 90.91}),
])
def test_an_old_name_still_answers_where_the_formula_is_the_same(name, inputs, answer):
    out = calculate(name, inputs)
    assert out["status"] == "success" and out["execution_result"] == answer


@pytest.mark.parametrize("name,part", [("concrete_volume_column", {"width_m": 1}), ("concrete_volume_slab", {"length_m": 4, "width_m": 3}),
                                       ("rebar_weight", {"diameter_mm": 16}), ("earned_value", {"ev": 5})])
def test_an_old_name_never_runs_on_sample_sizes(name, part):
    for given in ({}, part):
        out = calculate(name, given)
        assert out["status"] == "error" and any(w in out["error"] for w in ("not given", "needs")), out


@pytest.mark.parametrize("name", ["formwork_area_wall", "paint_area", "steel_beam_weight", "brick_count", "concrete_cost", "carbon_concrete"])
def test_an_old_name_that_is_gone_says_so_and_how_to_get_the_figure(name):
    out = calculate(name, {"length_m": 1})
    assert out["status"] == "error" and "no longer held" in out["error"]


# ── the Store's block ───────────────────────────────────────────────────────

def _store(given, params=None):
    return asyncio.run(FormulaExecutorBlock().process(given, params))


@pytest.mark.parametrize("given", [
    {}, None, 12345, "   ", "concrete_volume", {"text": "   ", "input": "   "}, {"formula_key": " "}, {"formula_key": "no such thing"},
    {"formula_description": "calculate concrete for my slab"}, {"formula_key": "concrete_volume_slab"},
    {"formula_key": "concrete_volume", "input_values": [1, 2]}, {"operation": "guess", "formula_key": "concrete_volume"},
    {"custom_code": "  "}, {"custom_code": 5}, {"custom_code": "result = 1", "input_values": 5},
])
def test_the_store_block_refuses_nothing_and_never_answers_with_the_list(given):
    out = _store(given)
    assert out["status"] == "error" and out["error"].strip() and "formula_library" not in out


def test_the_store_block_gives_the_list_and_one_formula_when_asked():
    out = _store({"operation": "list"})
    assert out["total_formulas"] == 34 and "concrete_volume" in out["formula_library"]
    one = _store({"operation": "describe", "formula_key": "concrete_volume"})
    assert one["inputs"]["length_m"] == {"label": "length", "type": "number", "required": False, "unit": "m", "range": "0 to 10000 m"}
    assert _store({"operation": "describe", "formula_key": "nothing like it"})["status"] == "error"
    assert _store({"action": "status"})["ready"] is True


def test_the_store_block_runs_with_the_name_and_figures_in_input_or_params():
    given = {"formula_key": "concrete_volume", "input_values": {"length_m": 10, "width_m": 8}}
    out = _store(given, {"input_values": {"thickness_m": "200 mm"}})
    assert out["result"]["volume_m3"] == 16.0
    assert given["input_values"] == {"length_m": 10, "width_m": 8}
    called_by_its_title = {"formula_description": "Concrete volume", "input_values": {"length_m": 3, "width_m": 2, "thickness_m": 1}}
    assert _store(called_by_its_title)["result"]["volume_m3"] == 6.0


@pytest.mark.parametrize("code,values,answer", [("result = a * b", {"a": 4, "b": 2.5}, 10.0),
                                                ("result = round(math.sqrt(a) + sum(rows), 3)", {"a": 16, "rows": [1, 2]}, 7.0)])
def test_a_callers_code_runs_where_the_operator_allows_it(code, values, answer, monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    assert _store({"custom_code": code, "input_values": values})["execution_result"] == answer


@pytest.mark.parametrize("code", ["result = ().__class__.__bases__[0].__subclasses__()", "result = type(5).__mro__",
                                  "import os\nresult = os.getcwd()", "result = open('x')", "x = 5"])
def test_plain_ways_out_are_stopped_and_a_missing_result_is_no_success(code, monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    out = _store({"custom_code": code, "input_values": {}})
    assert out["status"] == "error" and out["error"]


# ── the folder alone, as a product takes it ─────────────────────────────────

_ALONE = """
import json, os, sys
os.chdir(sys.argv[1]); sys.path.insert(0, "part")
import block
sizes = {"length_m": "20 ft", "width_m": 8, "thickness_m": "200 mm"}
out = [block.run(formula_key="concrete_volume", input_values=sizes),
       block.run(input={"formula_key": "unit_cost_total", "input_values": {"quantity": "9.754 m3", "unit_rate": "120 EUR/m3"}}),
       block.run(), block.run(input=None), block.run(input=5), block.run(custom_code="result = 1"), block.run(operation="list")]
print(json.dumps({"out": out, "others": [m for m in sys.modules if m.split(".")[0] in ("app", "block_registry", "pint", "numpy", "sympy")]}))
"""


def test_the_folder_works_alone_in_an_empty_place(tmp_path):
    shutil.copytree(FOLDER, tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    done = subprocess.run([sys.executable, "-I", "-c", _ALONE, str(tmp_path)], capture_output=True, text=True, check=True)
    got = json.loads(done.stdout)
    assert got["others"] == []
    volume, cost, *refused, held = got["out"]
    assert volume["result"]["volume_m3"] == 9.754
    assert (cost["execution_result"], cost["unit"]) == (1170.48, "EUR")
    assert [r["status"] for r in refused] == ["error"] * 4
    assert held["total_formulas"] == 34


def test_the_card_names_what_the_block_answers():
    card = json.loads((FOLDER / "block.json").read_text(encoding="utf-8"))
    assert card["package"] == "kformulas" and (FOLDER / card["package"]).is_dir()
    out = calculate("concrete_volume_slab", {"length_m": 1, "width_m": 1, "thickness_m": 1})
    listed = {o["name"] for o in card["outputs"]}
    assert set(out) <= listed
    assert FormulaExecutorBlock.version == card["version"]


# ── found by a second pair of eyes ─────────────────────────────────────


@pytest.mark.parametrize("length", ["5 m 20 cm", "5 m or 6 m", "5 m x 3 m", "5 m - 1 m", "7 ft 6 in"])
def test_a_second_figure_in_one_value_is_never_dropped(length):
    """ "5 m 20 cm" was worked as 5 m."""
    out = calculate("concrete_volume", {"length_m": length, "width_m": 3, "thickness_m": 1})
    assert out["status"] == "error" and length in out["error"]


@pytest.mark.parametrize("quantity, rate", [("3 x 4", "5 SAR"), ("3 bags or 4", "5 SAR"), (3, "5 SAR + 3 SAR"), (3, "5 SAR 50 halalas")])
def test_a_second_figure_in_a_count_or_an_amount_is_never_dropped(quantity, rate):
    assert calculate("unit_cost_total", {"quantity": quantity, "unit_rate": rate})["status"] == "error"


def test_a_digit_in_a_name_and_words_after_a_unit_are_no_second_figure():
    assert calculate("unit_cost_total", {"quantity": "10 M20 bolts", "unit_rate": "5 SAR"})["execution_result"] == 50
    assert calculate("concrete_volume", {"length_m": "5 m long", "width_m": 3, "thickness_m": 2})["result"]["volume_m3"] == 30


@pytest.mark.parametrize("given", [
    {"value": 100, "from_unit": "SAR", "to_unit": "USD"},
    {"value": 40, "from_unit": "EUR/m2", "to_unit": "GBP/m2"},
    {"value": "100 SAR", "from_unit": "USD", "to_unit": "USD"},
])
def test_one_currency_is_never_renamed_into_another(given):
    """100 SAR came out as 100 USD."""
    assert calculate("pe_unit_convert", given)["status"] == "error"


def test_a_price_is_put_per_another_area_in_its_own_currency():
    # 1 sf is 0.09290304 m2
    out = calculate("pe_unit_convert", {"value": 100, "from_unit": "SAR/m2", "to_unit": "SAR/sf"})
    assert (out["execution_result"], out["unit"]) == (9.290304, "SAR/sf")


@pytest.mark.parametrize("name, given", [
    ("pe_unit_convert", {"value": 1, "from_unit": "crew-day", "to_unit": "man-hour", "hours_per_day": 10, "crew_size": 5}),
    ("pe_unit_convert", {"value": 30, "from_unit": "man-hour", "to_unit": "crew-day", "hours_per_day": 10}),
    ("productivity_rate", {"output_quantity": 120, "labor_hours": "5 crew-days", "crew_size": 4, "hours_per_day": 8}),
])
def test_the_day_of_a_crew_is_not_the_day_of_one_man(name, given):
    """A day of a crew of 5 at 10 hours is 50 man-hours; it came out as 10 with the crew size given and not used."""
    out = calculate(name, given)
    assert out["status"] == "error" and "crew" in out["error"]


def test_a_cost_per_area_is_never_per_a_unit_the_area_was_not_read_in():
    """1,000,000 over 100 m2 was answered as 10,000 per sf; it is 929.03."""
    assert calculate("cost_per_area", {"total_cost": "1000000 SAR", "area": "100 m2", "area_unit": "sf"})["status"] == "error"
    per_m2 = calculate("cost_per_area", {"total_cost": "9290304 SAR", "area": "1000000 sf", "area_unit": "m2"})
    assert (per_m2["result"]["cost_per_area"], per_m2["units"]["cost_per_area"]) == (100, "SAR/m2")
    per_sf = calculate("cost_per_area", {"total_cost": "5000 SAR", "area": 1000, "area_unit": "sf"})
    assert (per_sf["result"]["cost_per_area"], per_sf["units"]["cost_per_area"]) == (5, "SAR/sf")


def test_two_names_of_one_figure_must_say_the_same():
    """pv 100 beside bcws 50 was worked on 50, and nothing said so."""
    out = calculate("calculate_evm", {"pv": 100, "bcws": 50, "ev": 90, "ac": 95})
    assert out["status"] == "error" and "one figure" in out["error"]
    assert calculate("calculate_evm", {"pv": 100, "bcws": "100", "ev": 90, "ac": 100})["result"]["SPI"] == 0.9


# ── found by a third pair of eyes ──────────────────────────────────────


@pytest.mark.parametrize("quantity,rate", [(1, "1.005"), (3, "0.335"), (3, "0.145"), ("7", "0.215"), (0.5, "33.35"), ("1,234,567.5", "98765.43"), (99999999.5, "9999.01")])
def test_half_a_cent_goes_up_whatever_a_float_makes_of_it(quantity, rate):
    """1 x 1.005 gave 1.00 and 3 x 0.335 gave 1.01, and both are 1.005."""
    out = calculate("unit_cost_total", {"quantity": quantity, "unit_rate": float(rate)})
    cents = (Decimal(str(quantity).replace(",", "")) * Decimal(rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    assert Decimal(str(out["execution_result"])) == cents and out["result"]["note"].endswith(f"= {cents}.")


def test_every_small_line_total_is_the_one_on_paper():
    for quantity in range(1, 40):
        for mills in range(5, 3000, 65):
            rate = Decimal(mills) / 1000
            got = calculate("unit_cost_total", {"quantity": quantity, "unit_rate": float(rate)})["execution_result"]
            assert Decimal(str(got)) == (quantity * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), (quantity, rate)


@pytest.mark.parametrize("name,inputs,key,figure", [
    ("calculate_interim_payment", {"gross_valuation": 20.1, "retention_percent": 5}, "retention_amount", 1.01),  # 1.005
    ("resource_line_cost", {"quantity": 3, "daily_output": 1, "day_rate": 0.145, "plant_fraction_of_labour": 0}, "labour_cost", 0.44),  # 0.435
    ("concrete_volume", {"length_m": 1.5, "width_m": 0.7, "thickness_m": 0.33}, "volume_m3", 0.347),  # 0.3465
    ("cost_per_area", {"total_cost": 1.005, "area": 1}, "cost_per_area", 1.01),
])
def test_the_other_formulas_round_the_same_way(name, inputs, key, figure):
    assert calculate(name, inputs)["result"][key] == figure


def test_a_measure_on_the_limit_is_within_it():
    # 0.3 - 0.1 is 0.2 on paper and 0.19999999999999998 in a float; 0.1 + 0.2 likewise runs over 0.3
    assert calculate("tolerance_check", {"measured": 0.2, "specified": 0.3, "tolerance_plus": 0.1})["result"]["within_tolerance"] is True
    assert calculate("tolerance_check", {"measured": 0.3, "specified": 0.1, "tolerance_plus": 0.2})["result"]["margin"] == 0


@pytest.mark.parametrize("huge", [10 ** 400, -(10 ** 400), 10 ** 5000, Decimal("1e400"), "1e400", "1e400 SAR", "SAR 1e400", {"value": 10 ** 400, "unit": "SAR"}], ids=[str(n) for n in range(8)])
def test_a_number_no_float_holds_is_refused_in_words(huge):
    for name, inputs in (("unit_cost_total", {"quantity": 2, "unit_rate": huge}), ("cost_plus_additions", {"cost": 5, "rates_percent": [huge], "basis": "on_cost"}),
                         ("calculate_payment", {"claimed_amount": huge, "certified_amount": 1, "retention_rate": 0})):
        out = calculate(name, inputs)
        assert out["status"] == "error" and "too large" in out["error"], out


def test_every_formula_refuses_a_number_too_large_and_none_breaks():
    for name, inputs, *_ in HAND:
        for key, value in inputs.items():
            if not isinstance(value, (bool, list)):
                assert calculate(name, {**inputs, key: 10 ** 400})["status"] == "error", (name, key)


@pytest.mark.parametrize("inputs,says", [
    ({"bac": 100, "ev": 500, "ac": 50, "pv": 90}, "earned value (ev) is 500"),
    ({"bac": "2 million SAR", "bcwp": "2.1 million SAR", "acwp": 1000000, "bcws": 1500000}, "earned value (bcwp) is 2,100,000"),
    ({"bac": 100, "ev": 50, "ac": 50, "pv": 101}, "planned value (pv) is 101"),
])
def test_no_part_of_the_work_is_worth_more_than_all_of_it(inputs, says):
    """BAC 100 and EV 500 gave a forecast of 10 with 50 already spent."""
    for name in ("calculate_evm", *(["earned_value"] if "ev" in inputs else [])):
        out = calculate(name, inputs)
        assert out["status"] == "error" and says in out["error"] and "budget at completion" in out["error"]
    at_the_end = calculate("calculate_evm", {"bac": 100, "ev": 100, "ac": 120, "pv": 100})
    assert at_the_end["result"]["EAC"] == 120


@pytest.mark.parametrize("name,inputs,key,assumed,given,before,after", [
    ("diaphragm_wall_panel_volume", {"panel_length": 6, "wall_thickness": 1, "excavation_depth": 30}, "volume_with_waste_m3",
     {"waste_factor": 1.1}, {"waste_factor": "5%"}, 198, 189),
    ("concrete_mix_proportions", {"wet_volume": 10, "cement_parts": 1, "sand_parts": 2, "aggregate_parts": 4, "waste_percent": 0}, "dry_volume",
     {"dry_volume_factor": 1.54}, {"dry_volume_factor": 1.5}, 15.4, 15),
    # 0.3 x 100 = 30, + 1.839 x 10 = 18.39, + 0.16 x 5 = 0.8; with 2,000 kg and 200 l: 30 + 20 + 1
    ("cost_buildup_concrete", {**_NO_SILICA, "quantity_m3": 2, "cement_kg_m3": 300, "cement_price_per_t": 100, "aggregate_price_per_t": 10,
                               "water_price_per_m3": 5, "plasticizer_lit_m3": 0, "plasticizer_price_per_lit": 0, "plant_cost_per_m3": 0,
                               "labour_cost_per_m3": 0, "erection_per_m3": 0, "power_per_m3": 0, "indirect_per_m3": 0,
                               "indirect_percent": 0, "margin_percent": 0, "waste_percent": 0}, "material_cost_per_m3",
     {"aggregate_kg_m3": 1839, "water_l_m3": 160}, {"aggregate_kg_m3": 2000, "water_l_m3": 200}, 49.19, 51),
])
def test_a_waste_or_a_mix_nobody_gave_is_named_and_can_be_changed(name, inputs, key, assumed, given, before, after):
    out = calculate(name, inputs)
    assert {a["name"]: a["value"] for a in out["assumptions"]} == assumed and out["result"][key] == before
    assert all(a["meaning"] and a["name"] in a["change"] and "physical constant" not in json.dumps([a, describe(name)]) for a in out["assumptions"])
    changed = calculate(name, {**inputs, **given})
    assert changed["assumptions"] == [] and changed["result"][key] == after


@pytest.mark.parametrize("name,inputs", [
    ("calculate_interim_payment", {"gross_valuation": 1000, "retention_percent": 10}),
    ("calculate_payment", {"claimed_amount": 1000, "certified_amount": 1000, "retention_rate": 0.1}),
    ("interim_payment_to_date", {"work_value_to_date": 1000, "retention_percent": 10, "previously_certified": 0}),
])
def test_no_retention_limit_is_the_contracts_to_say(name, inputs):
    """5% was called the FIDIC retention cap."""
    out = calculate(name, inputs)
    (limit,) = out["assumptions"]
    assert limit["name"] == "retention_limit" and "contract sets it" in limit["meaning"] and "5%" not in json.dumps(out["result"])
    capped = calculate("interim_payment_to_date", {"work_value_to_date": 1000, "retention_percent": 10, "previously_certified": 0, "retention_limit": 60})
    assert capped["assumptions"] == [] and capped["result"]["retention_to_date"] == 60


@pytest.mark.parametrize("sizes,second", [
    ({"length_m": 5, "width_m": 4, "thickness_m": 0.2}, {"diameter_m": 1}),
    ({"diameter_m": 1, "height_m": 3}, {"length_m": 7}),
    ({"top_width_m": 2, "bottom_width_m": 1, "depth_m": 0.5, "length_m": 10}, {"thickness_m": 0.3}),
])
def test_sizes_of_two_shapes_are_not_one_volume(sizes, second):
    """A diameter beside three sides was dropped without a word."""
    out = calculate("concrete_volume", {**sizes, **second})
    assert out["status"] == "error" and "more than one shape" in out["error"] and next(iter(second)) in out["error"]
    shape = calculate("concrete_volume", sizes)["result"]["shape"]
    named = calculate("concrete_volume", {**sizes, **second, "shape": shape})
    assert named["result"] == calculate("concrete_volume", {**sizes, "shape": shape})["result"] and set(named["not_used"]) == set(second)


def test_one_height_under_two_names_is_one_size():
    out = calculate("concrete_volume", {"diameter_m": 1, "height_m": 3, "thickness_m": 3})
    assert out["status"] == "success" and out["not_used"] == {}


@pytest.mark.parametrize("name,inputs,extra", [
    ("crane_cost_estimate", {"num_cranes": 1, "duration_months": 1, "dry_hire_rate_per_month": 1000, "include_operator": "no", "include_riggers": "no",
                             "mobilization_per_crane": 0, "demobilization_per_crane": 0, "remote_area_factor": 1}, {"operator_rate_per_month": 700}),
    ("labour_productivity_report_line", {"budget_manhours_per_unit": 2, "quantity_to_date": 300, "hours_this_period": 260, "forecast_quantity": 600},
     {"budget_hours": 900, "budget_quantity": 600}),
    ("interior_finishes_takeoff", {"floor_area_m2": 12, "perimeter_m": 14, "room_count": 1, "floor_to_ceiling_m": 2.5, "doors_per_room": 0,
                                   "shared_wall_fraction": 1, "window_deduction_m2": 1.5}, {"door_width_m": 0.9, "door_height_m": 2.1}),
    ("mobilization_cost_estimate", {"num_personnel": 10, "duration_months": 6, "include_offices": False, "include_safety_medical": "no", "include_it": False,
                                    "include_warehouse_equipment": False, "include_camp": False, "transport_rate_per_person_month": 100,
                                    "demobilization_cost": 5000, "remote_area_factor": 1}, {"camp_setup_cost": 20000}),
    ("pe_unit_convert", {"value": 100, "from_unit": "ft2", "to_unit": "m2"}, {"crew_size": 5}),
    ("concrete_volume", {"length_m": "20 ft", "width_m": 8, "thickness_m": 1}, {"hours_per_day": 10}),
])
def test_a_figure_that_was_given_and_not_used_is_named(name, inputs, extra):
    plain, more = calculate(name, inputs), calculate(name, {**inputs, **extra})
    assert plain["not_used"] == {} and set(more["not_used"]) == set(extra)
    figures = [{k: v for k, v in out["result"].items() if isinstance(v, (int, float))} for out in (plain, more)]
    assert figures[0] == figures[1]


def test_a_figure_that_cannot_be_worked_is_named():
    assert calculate("calculate_evm", {"pv": 5, "ev": 4, "ac": 5})["not_worked"] == ["EAC", "ETC", "VAC"]
    assert calculate("calculate_payment", {"claimed_amount": 5, "certified_amount": 5, "retention_rate": 0})["not_worked"] == ["percent_complete"]


def test_nothing_of_how_the_formulas_came_about_is_shown_to_a_user():
    shown = json.dumps([describe(name) for name in list_formulas()["formula_library"]])
    assert not [word for word in ("owner's", "12 Dec", "policy") if word in shown]
