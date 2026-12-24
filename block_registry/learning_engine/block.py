"""A product's formulas corrected by what its jobs turned out to be, as a part of the product.

The whole code is in ``learning_core/`` beside this file and needs nothing but Python.

    engine = LearningEngine(FileLearningStore("data/learning.json"))  # or the product's own store: load() and save(state)
    correction = {"formula_id": "concrete_cost", "predicted": 125000, "actual": 118000}
    out = await engine.process({"operation": "record_correction", "correction_data": correction})
    out["saved"], out["sample_count"], out["updated_coefficients"]    # after 5 corrections: a scale and a bias
    out["tier_level"], out["tier_gated_by"]                           # bronze to platinum, and what holds it back
    await engine.process({"operation": "status"})                     # every formula, its tier and its error

A product with several customers names one in each call, ``process(request, {"customer": "Alpha"})`` or ``run(..., customer=
"Alpha")``: that call then records, fits, shows and resets Alpha's corrections and no others.

Any number of engines, in any number of processes, may share one file: each reads, changes and writes it in its turn.
Without a store the engine keeps to memory, and each answer says ``saved: false``.
"""

from __future__ import annotations

import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from learning_core import FileLearningStore, LearningEngine, MemoryLearningStore

__all__ = ["FileLearningStore", "LearningEngine", "MemoryLearningStore", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call. ``input`` holds the request (or its fields are given as they are). ``store_path``, a file, or
    ``storage_backend``, a store, is where it is kept: the program names it, a name inside ``input`` is not followed.
    What stands beside ``input`` is the product's word: where the request says otherwise the call is refused.
    Without one this call has a memory of its own, and what it records is gone with it: ``saved`` is false."""
    store, path = kwargs.pop("storage_backend", None), kwargs.pop("store_path", None)
    if store is None and path is not None:
        try:
            store = FileLearningStore(path)
        except ValueError:
            return {"status": "error", "error": "store_path must be the path of a file"}
    request = kwargs.pop("input", None)

    def work() -> dict[str, Any]:
        return asyncio.run(LearningEngine(store).process(request, kwargs))

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return work()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(work).result()
