"""Learning Engine for the Store. The code is the block's own, in block_registry/learning_engine/learning_core; this class
gives it the Store's way of being called, its experiment log and its retraining queue."""

from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from block_registry.learning_engine.learning_core import LearningEngine
from block_registry.learning_engine.learning_core.engine import SAME, TAKES


class LearningEngineBlock(LearningEngine, UniversalBlock):
    name = "learning_engine"
    version = "1.2.0"
    description = "Tier promotion + coefficient tuning: learns from user corrections to improve formula accuracy"
    layer = 3
    tags = ["domain", "construction", "ml", "learning", "coefficients", "tier"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *(name for names in SAME for name in names))

    default_config = {
        "promotion_mae_threshold": 0.05,   # 5% MAE to promote
        "min_samples_for_training": 5,
        # No path here: the store is handed in as ``storage_backend``. A local file path in a block is the
        # thing KERNEL_DEFAULTS 1.5 exists to stop.
    }

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"correction_data": {"formula_id": "concrete_cost", "predicted": 125000, "actual": 118000}, "operation": "record_correction"}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "tier_level", "type": "text", "label": "Tier"},
                {"name": "updated_coefficients", "type": "json", "label": "Coefficients"},
                {"name": "promotion_flag", "type": "boolean", "label": "Promoted"},
                {"name": "saved", "type": "boolean", "label": "Saved"},
            ],
        },
        "quick_actions": [
            {"icon": "📈", "label": "Check Tier", "prompt": "Show tier levels for all formulas"},
            {"icon": "🔧", "label": "Tune", "prompt": "Tune coefficients from latest corrections"},
            {"icon": "📊", "label": "Performance", "prompt": "Show model performance metrics"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        UniversalBlock.__init__(self, hal_block, config)
        self._begin()

    def _log_drift(self, event: Dict[str, Any], sample_size: int) -> None:
        super()._log_drift(event, sample_size)
        from app.core.mlflow_tracker import tracker

        with tracker.start_run(f"drift-{event['formula_id']}"):
            tracker.log_metrics({
                "accuracy_at_promotion": event["from_accuracy"],
                "current_accuracy": event["to_accuracy"],
                "drift_delta": event["from_accuracy"] - event["to_accuracy"],
                "sample_size": float(sample_size),
            })
            for name in ("formula_id", "tier_before", "tier_after", *(("customer",) if "customer" in event else ())):
                tracker.log_param(name, event[name])

    def _retrain(self, formula_id: str, *customer: str) -> bool:
        """Celery takes it when a broker is set; otherwise it is worked at once. Another engine that holds no history of
        this formula, or an error, is nobody taking it."""
        from app.tasks.learning_retrain import retrain_formula

        done = retrain_formula.delay(formula_id, *customer)
        return not (isinstance(done, dict) and (done.get("status") == "error" or done.get("reason") == "insufficient_history"))
