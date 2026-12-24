"""Construction v2: the construction actions of the Shovel, as they run there.

The whole code is the block's own folder, ``block_registry/construction_v2``: a copy of the Shovel's container and a door to it,
which is what a product copies. This class gives it the Store's way of being called.
"""

from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from block_registry.construction_v2.block import OFFERED, ask


class ConstructionBlockV2(UniversalBlock):
    """The caller names an action and gives its fields; the answer is the Shovel's."""

    name = "construction_v2"
    version = "4.0"
    description = (
        "The construction actions of the Shovel, copied as they run there: a work breakdown with its programme (critical path, working week, holidays), look-ahead, "
        "people on site, procurement, inspection and information requests, payment certificate, cash flow, earned value, commissioning, claims, variations, tenders "
        "and the calculation of a named formula. The caller names the action. Rates, norms and percentages in it are the Shovel's own: each can be given by the "
        "caller, and the answer shows the one used where the Shovel shows it; the unit rates are indicative. "
        "What the Shovel has not finished stays an empty list here too (parts of the manual, the tender and the buying plan). No model, no network."
    )
    layer = 3
    tags = ["domain", "construction", "aec", "schedule", "cost"]
    requires: list = []
    default_config: Dict[str, Any] = {}
    server_words = ()  # the action finds each field in both of its places
    ACTIONS = OFFERED

    ui_schema = {
        "input": {"type": "json", "multiline": True,
                  "placeholder": '{"action": "payment_certificate", "contract_value": 1000000, "work_done_percent": 40, "retention_percent": 5}'},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
        # the fields most asked for; an action takes every field that it takes in the Shovel
        "input_fields": [
            {"name": "rows", "type": "array", "label": "The works, each with id, name, wbs, predecessors, and either duration_days or quantity, norm, crew and shift_hours; each figure is {value, unit, basis: {label}}",
             "actions": ["generate_wbs"]},
            {"name": "changes", "type": "array", "label": "Figures to change in the schedule of the conversation: rows, figure, value",
             "actions": ["generate_wbs"]},
            {"name": "boq_items", "type": "array", "label": "Rows of a bill: item_key, description, quantity, unit, productivity_rate",
             "actions": ["generate_wbs"]},
            {"name": "work_weekdays", "type": "array", "label": "The project's working days, 0 is Monday; without them no calendar dates are given",
             "actions": ["generate_wbs", "resource_histogram"]},
            {"name": "holidays", "type": "array", "label": "Days that are not worked",
             "actions": ["generate_wbs", "resource_histogram"]},
            {"name": "start_date", "type": "string", "label": "The first day",
             "actions": ["generate_wbs", "resource_histogram"]},
            {"name": "activities", "type": "array", "label": "Works with their start and finish",
             "actions": ["look_ahead", "resource_histogram"]},
            {"name": "calculation", "type": "string", "label": "The name of the formula",
             "actions": ["construction_calc"]},
            {"name": "params", "type": "json", "label": "The figures of the formula",
             "actions": ["construction_calc"]},
            {"name": "boq", "type": "array", "label": "Rows of the bill: description, quantity, unit, rate, category, lead_time_weeks",
             "actions": ["procurement_list_generator", "value_engineering", "submittal_log_generator"]},
            {"name": "contract_value", "type": "number", "label": "The contract sum",
             "actions": ["payment_certificate", "cash_flow_forecast", "change_order_impact"]},
            {"name": "work_done_percent", "type": "number", "label": "Work done to date",
             "actions": ["payment_certificate"]},
            {"name": "retention_percent", "type": "number", "label": "Without it the Shovel's own 10 is used, and the answer says so",
             "actions": ["payment_certificate"]},
            {"name": "payment_terms", "type": "json", "label": "advance_payment, retention, payment_delay_days, mobilization_duration; the Shovel's own stand where one is not given, and the answer says which",
             "actions": ["cash_flow_forecast"]},
            {"name": "bac", "type": "number", "label": "Budget at completion",
             "actions": ["evm_calculate"]},
            {"name": "pv", "type": "number", "label": "Planned value",
             "actions": ["evm_calculate"]},
            {"name": "ev", "type": "number", "label": "Earned value",
             "actions": ["evm_calculate"]},
            {"name": "ac", "type": "number", "label": "Actual cost",
             "actions": ["evm_calculate"]},
            {"name": "systems", "type": "array", "label": "The systems to test or guarantee",
             "actions": ["commissioning_checklist", "warranty_maintenance_schedule"]},
            {"name": "text", "type": "string", "label": "The facts of the paper to draft, in words",
             "actions": ["wir_form", "rfi_generator", "job_requisition", "rfp_draft", "safety_briefing"]},
            {"name": "file_path", "type": "string", "label": "A Primavera file (.xer, .xml) or the contract (.pdf); only beside the input",
             "actions": ["parse_primavera_schedule", "primavera_parse", "process_contract"]},
            {"name": "schedule_file", "type": "string", "label": "A Primavera file (.xer); only beside the input",
             "actions": ["look_ahead", "resource_histogram", "cash_flow_forecast"]},
            {"name": "baseline_file", "type": "string", "label": "The planned programme (.xer); only beside the input",
             "actions": ["parse_primavera_schedule", "forensic_delay_analysis"]},
            {"name": "updated_file", "type": "string", "label": "The programme as it is (.xer); only beside the input",
             "actions": ["forensic_delay_analysis"]},
            {"name": "conversation_id", "type": "string", "label": "Whose schedule is kept and changed; only beside the input",
             "actions": ["generate_wbs"]},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        return await ask(input_data, params)
