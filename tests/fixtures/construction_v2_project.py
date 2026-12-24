"""One invented project, from its quantities to its handover, each step fed by the answers before it.

``project(call, folder)`` gives every answer; ``call(action, **fields)`` is one side: the block, or the Shovel itself. Run as a
program it writes what the Shovel gives, which is what the block is compared with::

    python tests/fixtures/construction_v2_project.py <folder of the Shovel> [<file of words>]

What is random or of the day it runs on (``PASSES``, and the number of a RISK-0000) is left out on both sides; every other date is
the project's own. The words are those that ``scripts/copy_from_shovel.py`` made neutral in the copy.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

EXPECTED = Path(__file__).with_suffix(".json")
#: A random id, and the fields that hold today's date.
PASSES = {"wbs_id", "date_issued", "response_required_by", "timestamp", "generated_at", "analysis_date", "report_date", "notification_date", "date", "date_identified",
          "submission_date", "created_at", "claim_number", "document_number", "reporting_period"}


def still(answer: Any) -> Any:
    if isinstance(answer, dict):
        return {str(k): still(v) for k, v in answer.items() if k not in PASSES}
    if isinstance(answer, str):
        return re.sub(r"\bRISK-\d+\b", "RISK-", answer)
    return [still(v) for v in answer] if isinstance(answer, (list, tuple)) else answer


def _stated(value: float, unit: str = "", label: str = "bill") -> dict:
    return {"value": value, "basis": {"label": label}, **({"unit": unit} if unit else {})}


def _row(rid: str, name: str, quantity: float, unit: str, norm: float, crew: int, *before: tuple) -> dict:
    return {"id": rid, "name": name, "wbs": ["Depot", name.split()[0]], "quantity": _stated(quantity, unit), "norm": _stated(norm, "mh_per_unit", "norm of the works"),
            "crew": _stated(crew, label="site"), "shift_hours": _stated(8, label="site"),
            "predecessors": [{"id": p[0], "type": p[1], "lag_days": p[2]} for p in before]}


def _xer(activities: list) -> str:
    """The programme as a Primavera file."""
    number = {a["id"]: str(100 + i) for i, a in enumerate(activities)}
    out = ["ERMHDR\t19.12", "%T\tCALENDAR", "%F\tclndr_id\tclndr_name\tday_hr_cnt", "%R\t1\tFive days\t8", "%T\tPROJECT", "%F\tproj_id\tproj_short_name\tlast_recalc_date",
           "%R\t1\tDEPOT\t2027-03-01 08:00", "%T\tRSRC", "%F\trsrc_id\trsrc_name\trsrc_short_name\trsrc_type", "%R\t7\tSite crew\tCREW\tRT_Labor", "%T\tTASK",
           "%F\ttask_id\tproj_id\tclndr_id\ttask_code\ttask_name\ttask_type\tstatus_code\ttarget_drtn_hr_cnt\tremain_drtn_hr_cnt\ttotal_float_hr_cnt\tearly_start_date\tearly_end_date"]
    for a in activities:
        hours = 8 * a["duration_days"]
        out.append("\t".join(["%R", number[a["id"]], "1", "1", a["id"], a["name"], "TT_Task", "TK_NotStart", str(hours), str(hours), str(8 * a["total_float_days"]),
                              f"{a['early_start_date']} 08:00", f"{a['early_finish_date']} 17:00"]))
    out += ["%T\tTASKPRED", "%F\ttask_pred_id\ttask_id\tpred_task_id\tpred_type\tlag_hr_cnt"]
    links = [(a["id"], p) for a in activities for p in a["predecessors"]]
    out += [f"%R\t{i}\t{number[a]}\t{number[p]}\tPR_FS\t0" for i, (a, p) in enumerate(links, 1)]
    out += ["%T\tTASKRSRC", "%F\ttaskrsrc_id\ttask_id\trsrc_id\ttarget_qty\tremain_qty"]
    out += [f"%R\t{i}\t{number[a['id']]}\t7\t{a['total_manhours']}\t{a['total_manhours']}" for i, a in enumerate(activities, 1)]
    return "\n".join([*out, "%E", ""])


def project(call: Callable[..., dict], folder: Path) -> dict[str, dict]:
    said: dict[str, dict] = {}

    def ask(step: str, action: str, **fields: Any) -> dict:
        said[step] = json.loads(json.dumps(call(action, **fields), default=str))
        assert said[step].get("status") != "error", f"{step}: {said[step].get('error')}"
        return said[step]

    # quantities
    slab = ask("concrete of the slab", "construction_calc", calculation="concrete_volume", params={"length_m": 40, "width_m": 25, "thickness_m": 0.3})["result"]
    dig = ask("earth to dig", "construction_calc", calculation="excavation_volume", params={"length_m": 42, "width_m": 27, "depth_m": 1.5})["result"]
    ask("the same by its words", "formula_execute", text="concrete_volume of the slab", length_m=40, width_m=25, thickness_m=0.3)
    concrete, earth = slab["volume_m3"], dig["bank_volume_m3"]
    # work breakdown and programme, on the project's own week; then a change to it
    week = {"work_weekdays": [0, 1, 2, 3, 4], "holidays": ["2027-04-05"], "start_date": "2027-03-01"}
    rows = [_row("A", "Bulk excavation", earth, "m3", 0.15, 4), _row("B", "Rebar to slab", 38, "t", 23, 12, ("A", "FS", 0)),
            _row("C", "Concrete slab", concrete, "m3", 1.2, 10, ("B", "FS", 0)), _row("D", "Structural steel frame", 85, "t", 18, 14, ("C", "FS", 7)),
            _row("E", "Blockwork walls", 1200, "m2", 1.1, 12, ("C", "FS", 7)), _row("F", "Electrical installation", 950, "m2", 0.9, 8, ("D", "FS", 0), ("E", "SS", 5)),
            _row("G", "Pump room pipework", 320, "m", 1.6, 6, ("E", "FS", 0))]
    talk = {"conversation_id": "depot"}
    ask("programme", "generate_wbs", rows=rows, mode="new", **week, **talk)
    programme = ask("programme with more people", "generate_wbs", rows=[], changes=[{"rows": ["D"], "figure": "crew", "value": 20, "label": "the contractor"}], **talk)
    works, finish = programme["activities"], programme["summary"]["project_finish"]
    # the bill, its own work breakdown with a long delivery
    bill = [{"item_key": f"{code}", "description": a["name"], "quantity": a["row"]["quantity"]["value"], "unit": a["row"]["quantity"]["unit"], "rate": price, "category": trade,
             "lead_time_weeks": lead, "productivity_rate": f"{speed} {a['row']['quantity']['unit']} per day"}
            for a, (code, price, trade, lead, speed) in zip(works, [("E210", 9.5, "Earthworks", None, 200), ("G510", 1150, "Reinforcement", 4, 4), ("F110", 160, "Concrete", 1, 60),
                                                                 ("M110", 2900, "Steel", 14, 8), ("U110", 55, "Masonry", 3, 80), ("X110", 120, "Electrical", 20, 40), ("I110", 85, "Mechanical", 8, 30)])]
    ask("work breakdown of the bill", "generate_wbs", boq_items=bill, project_type="infrastructure", procurement_lead_times=[{"equipment": "switchgear", "lead_time_days": 90}], **week)
    ask("a programme in words", "generate_wbs", brief="Site clearance 1 Mar 2027 to 12 Mar 2027; Slab 15 Mar 2027 to 9 Apr 2027; use 6 days per slab", **week)
    # what is next, and who is on site
    dated = [{"name": a["name"], "start": a["early_start_date"], "finish": a["early_finish_date"]} for a in works]
    ahead = ask("next four weeks", "look_ahead", activities=dated, as_of=works[1]["early_start_date"], weeks=4)
    ask("activities by week", "resource_histogram", activities=works, **week)
    slower = ask("programme after the late access", "generate_wbs", rows=[], changes=[{"rows": ["A"], "figure": "crew", "value": 2}], **talk)
    lost = slower["summary"]["total_duration_days"] - programme["summary"]["total_duration_days"]
    (folder / "plan.xer").write_text(_xer(works), encoding="cp1252")
    (folder / "now.xer").write_text(_xer(slower["activities"]), encoding="cp1252")
    plan, now = str(folder / "plan.xer"), str(folder / "now.xer")
    ask("people by month", "resource_histogram", schedule_file=plan, period_unit="month", **week)
    ask("programme file", "primavera_parse", file_path=plan, near_critical_band_days=5)
    ask("programme against its plan", "parse_primavera_schedule", file_path=now, baseline_file=plan, near_critical_band_days=5)
    late = ask("why it is late", "forensic_delay_analysis", baseline_file=plan, updated_file=now, method="windows", delay_events=[
        {"description": "Late access", "activity_id": "A", "delay_days": lost, "date": works[0]["early_start_date"], "critical": True, "compensable": True, "excusable": True}])
    # money: price, buy, vary
    bought = ask("what to order", "procurement_list_generator", boq=[{k: v for k, v in b.items() if k != "productivity_rate"} for b in bill], schedule_start_date="2027-03-01")
    ask("indicative cost", "estimate_costs", quantities={"concrete": {"quantity": concrete, "unit": "m3"}, "rebar": {"quantity": 38000, "unit": "kg"}}, location="London")
    price = bought["total_procurement_cost"]
    ask("ways to save", "value_engineering", boq=bill, target_savings_percent=5)
    ask("offers", "tender_bid_analysis", bids=[{"contractor_name": "Bidder A", "total_price": price * 1.04, "quality_score": 82, "duration_days": 150},
                                                      {"contractor_name": "Bidder B", "total_price": price * 0.97, "quality_score": 74, "duration_days": 165}], budget=price)
    ask("a variation", "variation_order_manager", variation_data={"description": "Second access door", "lines": [
        {"kind": "ADD", "description": "Steel door", "quantity": 2, "unit": "nr", "rate": 1800, "amount": 3600}], "schedule_impact_days": 2}, contract_value=price)
    ask("what the change does", "change_order_impact", description="Second access door", direct_cost=3600, contract_value=price, schedule_impact_days=2)
    ask("a claim", "claims_builder", delay_events=[{"description": "Late access", "delay_days": late["project_duration"]["net_delay"], "date": works[0]["early_start_date"], "cost_impact": 9000}],
        contract_value=price, claim_type="eot")
    # the site's papers
    pour = next(a for a in works if a["id"] == "C")
    ask("inspection before the pour", "wir_form", text=f"WIR for the slab pour, {concrete:g} m3 of C35 concrete", location="Grid A to F", activity=pour["name"])
    ask("questions", "rfi_generator", project_name="Depot", drawing_ref="S-201",
        issues=[{"description": f"{a['name']}: confirm the setting-out before {a['start']}", "type": "structural", "severity": "high"} for a in ahead["activities"]])
    ask("staff wanted", "job_requisition", text=f"Request {pour['manpower']:g} concrete workers for the slab from {pour['early_start_date']}")
    ask("call for offers", "rfp_draft", text="Design and supply of the switchgear of the depot")
    ask("talk on safety", "safety_briefing", text=f"{pour['name']} at the depot, {concrete:g} m3 in one pour")
    ask("papers to submit", "submittal_log_generator", boq=bill)
    ask("risks", "risk_register_auto_populate", risks=[{"description": "Switchgear is late", "probability": 4, "impact": 4, "category": "procurement"}])
    ask("built against drawn", "as_built_deviation_report", tolerance_mm=10, measurements=[{"type": "slab thickness", "value": 312, "unit": "mm"}],
        design_measurements=[{"type": "slab thickness", "value": 300, "unit": "mm"}])
    # progress, certificate, cash, earned value
    ask("progress", "progress_tracker", planned_percent=45, actual_percent=40)
    paid = ask("certificate", "payment_certificate", contract_value=price, work_done_percent=40, previous_certified=round(price * 0.2, 2), retention_percent=5, advance_payment=price * 0.1,
               contractor_name="Bidder B", payment_period="Month 3")
    months = max(2, round(programme["summary"]["total_duration_days"] / 21))
    cash = ask("cash", "cash_flow_forecast", contract_value=price, duration_months=months, project_start_date="2027-03-01", payment_terms={"retention": 0.05, "advance_payment": 0.1})
    ask("earned value", "evm_calculate", bac=price, pv=cash["s_curve_data"][months // 2]["cumulative_value"], ev=paid["valuation"]["gross_valuation"],
        ac=round(paid["valuation"]["gross_valuation"] * 1.06, 2))
    # handover
    systems = ["electrical", "plumbing", "reservoir"]
    ask("tests before handover", "commissioning_checklist", systems=systems, substantial_completion_date=finish)
    ask("guarantees", "warranty_maintenance_schedule", systems=["mechanical", "electrical", "plumbing"], handover_date=finish, defects_liability_months=12, project_name="Depot")
    ask("manual", "om_manual_generator", project_name="Depot", equipment_list=[{"tag": "P-1", "description": "Transfer pump", "system_type": "plumbing"}])
    ask("carbon", "carbon_footprint_calculator", quantities={"concrete_m3": concrete, "rebar_t": 38, "steel_t": 85})
    ask("sustainability", "esg_sustainability_report", boq=bill, period="2027", manpower={"total_workers": max(a["manpower"] for a in works), "incidents": 0, "training_hours": 40},
        project_data={"floor_area_m2": 1000})
    ask("whom to buy from", "procurement_optimizer", boq=[{"id": b["item_key"], "material_type": b["category"].lower(), "quantity": b["quantity"], "unit": b["unit"], "required_date": a["early_start_date"]}
                                                      for a, b in zip(works, bill) if b["lead_time_weeks"]],
        suppliers=[{"name": "Supplier A", "lead_time": 6, "price_score": 80, "delivery_score": 70}, {"name": "Supplier B", "lead_time": 4, "price_score": 72, "delivery_score": 90}])
    return {step: still(answer) for step, answer in said.items()}


def _shovel(root: Path) -> Callable[..., dict]:
    """The Shovel's own container, with its own parser and benchmark block."""
    sys.path.insert(0, str(root))
    from app.blocks.historical_benchmark import HistoricalBenchmarkBlock
    from app.blocks.primavera_parser import PrimaveraParserBlock
    from app.containers.construction import ConstructionContainer

    container = ConstructionContainer()
    container.wire("primavera_parser", PrimaveraParserBlock())
    container.wire("historical_benchmark", HistoricalBenchmarkBlock())
    return lambda action, **fields: asyncio.run(container.route(action, {**fields, "action": action}, {**fields, "action": action}))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as place:
        os.environ["DATA_DIR"] = place
        answers = project(_shovel(Path(sys.argv[1]).resolve()), Path(place))
    text = json.dumps(answers, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    if len(sys.argv) > 2:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
        from copy_from_shovel import neutral

        text, _ = neutral(text, json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))
    EXPECTED.write_text(text, encoding="utf-8", newline="\n")
    print(len(answers), "steps")
