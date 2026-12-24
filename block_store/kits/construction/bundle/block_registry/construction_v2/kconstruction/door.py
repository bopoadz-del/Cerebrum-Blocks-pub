"""One call to one action of the Shovel's construction container.

The container in ``shovel/`` is a copy (``scripts/copy_from_shovel.py``); nothing of its work is done here. The caller names the
action. Every field of the call reaches the action in both of its places, as in the Shovel, and its answer is given back as it
is. An action that needs the Shovel's server is refused by its name with what it needs.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from shovel.app.blocks.historical_benchmark import HistoricalBenchmarkBlock
from shovel.app.blocks.primavera_parser import PrimaveraParserBlock
from shovel.app.containers.construction import ConstructionContainer

from .onecall import NotOneCall, one_call, plain_name

OFFERED = (
    "construction_calc", "formula_execute", "generate_wbs", "look_ahead", "resource_histogram", "parse_primavera_schedule", "primavera_parse", "schedule_risk",
    "forensic_delay_analysis", "progress_tracker", "evm_calculate", "extract_quantities", "estimate_costs", "cost_estimate", "procurement_list_generator",
    "procurement_analysis", "procurement", "procurement_optimizer", "value_engineering", "tender_bid_analysis", "payment_certificate", "cash_flow_forecast",
    "change_order_impact", "variation_order_manager", "claims_builder", "process_contract", "contract_review", "rfi_generator", "wir_form", "inspection_request",
    "job_requisition", "rfp_draft", "rfp_management", "safety_briefing", "submittal_log_generator", "risk_register_auto_populate", "as_built_deviation_report",
    "commissioning_checklist", "warranty_maintenance_schedule", "om_manual_generator", "carbon_footprint_calculator", "carbon_report", "esg_sustainability_report",
)
_PAPERS = "the Shovel's reader of papers, which works with its server and its other blocks"
_PICTURES = "a program that looks at pictures"
_BLOCK = "another block, which the Store has by itself: "
NOT_OFFERED = {
    "chat": "a language model",
    "process_document": _PAPERS, "auto_pipeline": _PAPERS, "extract_measurements": _PAPERS, "generate_construction_report": _PAPERS, "intelligent_workflow": _PAPERS,
    "process_specification_full": _BLOCK + "spec_analyzer", "analyze_spec": _BLOCK + "spec_analyzer", "spec_analyze": _BLOCK + "spec_analyzer",
    "drawing_qto": _BLOCK + "drawing_qto", "sympy_reason": _BLOCK + "sympy_reasoning", "learn": _BLOCK + "learning_engine", "recommend": _BLOCK + "recommendation_template",
    "bim_extract": _BLOCK + "bim_extractor", "bim_extractor": _BLOCK + "bim_extractor", "bim_analysis": _BLOCK + "bim_extractor", "bim_clash_detection": _BLOCK + "bim_extractor",
    "boq_process": "the Shovel's reader of bills, which works with its document index", "benchmark_lookup": "the Shovel's own rate card, which is not public",
    "qa_qc_inspection": _PICTURES, "safety_compliance_audit": _PICTURES, "safety_audit": _PICTURES, "track_progress": _PICTURES,
    "daily_site_report": "a weather service on the network, " + _PICTURES + " and one that writes down speech",
    "cde_post_rfi": "the connection to a common data environment", "cde_poll_events": "the connection to a common data environment",
    "digital_twin_sync": "the connection to a digital twin", "jetson_dispatch": "a processor on site", "orchestrate": "the Shovel's own router of actions",
    "health_check": "the Shovel's server, whose state it tells", "status": "the Shovel's server, whose state it tells",
}
#: Which file is read, and which conversation's schedule goes on, is the program's to say.
PLACES = {name: "" for name in ("file_path", "schedule_file", "baseline_file", "updated_file", "contract_file", "spec_file", "conversation_id")}
#: The Shovel's parser takes a path under these two names as well.
ALSO_PLACES = {"primavera_parse": ("text", "input")}
_DRAWINGS = "a reader of drawings (the Store has the block drawing_qto): give measurements and design_measurements"
NOT_TAKEN = {"project_id": "the Shovel's project store: give the figures themselves", "document_ids": "the Shovel's document index: give the figures themselves",
             "as_built_file": _DRAWINGS, "design_file": _DRAWINGS}


def _refused(error: str, action: Any = None, **more: Any) -> dict[str, Any]:
    return {"status": "error", **({"action": action} if action else {}), "error": error, **more}


def _container() -> ConstructionContainer:
    container = ConstructionContainer()
    container.wire("primavera_parser", PrimaveraParserBlock())
    container.wire("historical_benchmark", HistoricalBenchmarkBlock())
    return container


async def ask(inside: Any, beside: Any = None) -> dict[str, Any]:
    """``inside`` is the input, which may be what a request sent; ``beside`` is what the program says."""
    if isinstance(inside, str) and inside.lstrip().startswith("{"):
        try:
            inside = json.loads(inside)
        except ValueError as exc:
            return _refused(f"the input is no JSON object: {exc}")
    try:
        action = one_call(inside, beside, places=PLACES).get("action")
        places = PLACES | dict.fromkeys(ALSO_PLACES.get(action, ()) if isinstance(action, str) else (), "")
        fields = one_call(inside, beside, places=places)
    except NotOneCall as exc:
        return _refused(str(exc))
    if not isinstance(action, str) or action not in OFFERED:
        why = NOT_OFFERED.get(action) if isinstance(action, str) else None
        error = f"{action} is not offered here: it needs {why}" if why else f"there is no action {str(action)[:60]!r} here" if action else "name the action"
        return _refused(error, offered=list(OFFERED), not_offered=dict(NOT_OFFERED))
    for name in fields:
        if plain_name(name) in NOT_TAKEN:
            return _refused(f"{name} is not taken here: it needs {NOT_TAKEN[plain_name(name)]}", action)
    try:
        answer = await _container().route(action, copy.deepcopy(fields), copy.deepcopy(fields))
    except ImportError as exc:
        if (exc.name or "").split(".")[0] != "shovel":
            raise
        return _refused(f"what is asked of {action} is not offered here: it needs a model or another part of the Shovel's server ({exc.name})", action)
    except Exception as exc:  # noqa: BLE001 - as the Shovel's own block: the reason is the answer
        return _refused(f"{type(exc).__name__}: {exc}", action)
    if action == "generate_wbs" and answer.get("status") == "error" and fields.get("brief"):
        answer["not_offered"] = "a brief in free words is put into activities by a language model, which is not here: give rows, boq_items or activities with their two dates"
    return answer
