"""Reading IFC models: what they hold, in the model's own quantities and units, and which boxes run into each other.

    from ifcread import extract

    extract("tower.ifc")["quantities"]["walls"]["totals"]
"""

from .extract import MODELS, SETTINGS, TAKES, extract, gather
from .onecall import NotOneCall, one_call
from .model import IFC_CATEGORY_MAP, ModelError, boxes, category_of, global_id, number, of_types, opened_model, refusal, units_of

__all__ = ["IFC_CATEGORY_MAP", "MODELS", "SETTINGS", "TAKES", "ModelError", "NotOneCall", "boxes", "category_of", "extract", "gather", "global_id", "number",
           "of_types", "one_call", "opened_model", "refusal", "units_of"]
