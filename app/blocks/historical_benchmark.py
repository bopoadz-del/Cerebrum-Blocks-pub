"""Historical benchmark block: indicative unit rates, each for what it is a rate of.

The rates and the look-up are the block's own folder, ``block_registry/historical_benchmark/kunitrates``, which is what a
product copies. This class adds the ``record`` action: a sample of a real price goes to the learning_engine block.

A figure is given for a place only with a location factor from a table the operator supplies
(config["location_factors_path"] or LOCATION_FACTORS_PATH), whose row names its published source.
"""

import math
import os
from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from block_registry.learning_engine.learning_core.engine import CORRECTION
from block_registry.historical_benchmark.kunitrates import (
    SAME,
    TAKES,
    NotOneCall,
    load_location_factors,
    look_up,
    one_call,
)

__all__ = ["HistoricalBenchmarkBlock", "load_location_factors"]
#: The settings and the figures that ``record`` hands on to the learning_engine block.
_SETTINGS = ("promotion_mae_threshold", "min_samples_for_training")
_RECORD = ("correction_data", *CORRECTION, *_SETTINGS)


class HistoricalBenchmarkBlock(UniversalBlock):
    name = "historical_benchmark"
    version = "1.0.0"
    description = "Indicative construction unit rates, each for one item per its own unit with what it covers; a place is priced only with a sourced location factor"
    layer = 2
    tags = ["construction", "cost", "benchmark", "unit-rates"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *_RECORD, *(name for names in SAME for name in names))

    def _learning_engine(self) -> Any:
        """The one engine every sample goes to: with the storage this block was given, or the platform's own. A new one for
        each call would forget each sample with the call."""
        backend = self.config.get("storage_backend")
        if backend is None:
            return self.resolve_block("learning_engine")
        if getattr(self, "_own_engine", None) is None:
            from app.blocks.learning_engine import LearningEngineBlock

            self._own_engine = LearningEngineBlock(config={"storage_backend": backend})
        return self._own_engine

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        if isinstance(input_data, str) and not input_data.lstrip().startswith("{"):
            input_data = {"item": input_data}
        input_data, refusal = self.input_object(input_data, "give {'item': 'concrete', 'location': ...}")
        if refusal:
            return {"status": "error", "error": refusal}
        try:
            given = one_call(input_data, params, tuple(dict.fromkeys((*TAKES, *_RECORD))), SAME)
            correction = given.get("correction_data", {})
            if isinstance(correction, dict):  # a figure of the sample may stand in it or beside it, and is one figure
                sample = [k for k in CORRECTION if k in given and not (k == "unit" and given.get("action", "lookup") == "lookup")]
                correction = one_call(correction, {k: given[k] for k in sample}, CORRECTION)
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc)}
        action = given.get("action", "lookup")
        if action not in ("lookup", "record"):
            return {"status": "error", "error": f"Unknown action: {action}. Use: lookup, record"}

        if action == "record":
            # Delegate to the learning engine's real correction path — a
            # recorded sample must actually land in the credibility ledger,
            # not return a vacuous success.
            if not isinstance(correction, dict):
                return {"status": "error", "action": "record", "error": "correction_data must be a record"}
            formula_id, predicted, actual = (correction.get(name) for name in ("formula_id", "predicted", "actual"))
            if not formula_id or predicted is None or actual is None:
                return {
                    "status": "error",
                    "action": "record",
                    "error": "record requires correction_data or "
                             "formula_id + predicted + actual",
                }
            for name, value in (("predicted", predicted), ("actual", actual)):
                try:
                    fine = not isinstance(value, bool) and math.isfinite(float(value))
                except (TypeError, ValueError):
                    fine = False
                if not fine:
                    return {"status": "error", "action": "record", "error": f"{name} must be a number, not {value!r}"}
            try:
                engine = self._learning_engine()
                if engine is None:
                    return {"status": "error", "action": "record", "error": "the learning_engine block, which keeps the samples, is not here"}
                result = await engine.process(
                    {
                        "operation": "record_correction",
                        "correction_data": {
                            **correction,
                        },
                    },
                    {name: given[name] for name in _SETTINGS if name in given},
                )
                if result.get("status") == "success" and type(getattr(engine, "_store", None)).__name__ == "MemoryLearningStore":
                    result["saved"] = False
                    result["note"] = "Kept in memory until the program stops: give storage_backend to keep the samples."
                return {**result, "action": "record"}
            except Exception as exc:
                return {
                    "status": "error",
                    "action": "record",
                    "error": "learning_engine.record_correction failed: "
                             f"{type(exc).__name__}: {exc}",
                }

        asked = {name: given.get(name) for name in ("item", "location", "unit", "project_type")}
        return look_up(**asked, factors_path=self.config.get("location_factors_path") or os.environ.get("LOCATION_FACTORS_PATH"))
