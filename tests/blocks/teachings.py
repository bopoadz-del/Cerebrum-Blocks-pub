"""What the tests about the teaching packs share: a field's teaching, as the model gets it."""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKS = ROOT / "block_store" / "packs"
FIELDS = sorted(p.name[len("teaching_"):] for p in PACKS.glob("teaching_*"))


def raw(field: str) -> bytes:
    return (PACKS / f"teaching_{field}" / "teaching.json").read_bytes()


def taught(field: str) -> dict:
    return json.loads(raw(field))


def holds(teaching: dict, rule: tuple[str, ...]) -> list[str]:
    """The methods in which one single step says all parts of a rule: parts that stand
    in different steps are not one rule."""
    return [k["name"] for k in teaching["kernels"]
            if any(all(re.search(part, step) for part in rule) for step in k["steps"])]


def missing(teaching: dict, rules) -> list[tuple[str, ...]]:
    return [rule for rule in rules if not holds(teaching, rule)]


def assistant(folder: Path):
    """An assistant of the kernel_harness block, with nothing loaded."""
    path = ROOT / "block_registry" / "kernel_harness" / "block.py"
    spec = importlib.util.spec_from_file_location("kernel_harness_for_teachings", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Assistant(folder, "Any company")


def loaded(folder: Path, *fields: str):
    made = assistant(folder)
    for field in fields:
        assert made.load_knowledge([("teaching.json", raw(field))], publish=True)["status"] == "ok", field
    return made


def evaluate(made, formula: str, inputs: dict) -> float:
    registry = made.harness.registry
    return registry.evaluate(registry.get(f"enterprise.{formula}"), inputs)
