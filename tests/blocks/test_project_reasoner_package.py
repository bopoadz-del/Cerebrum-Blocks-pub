"""The reasoner block package ships whole and stays in sync with its donors."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.blocks import get_block
from app.blocks.project_reasoner.plan_executor import PlanExecutor
from app.blocks.project_reasoner.schemas.execution_plan import ExecutionPlan, PlanStep
from app.blocks.project_reasoner.schemas.project_session import ProjectSession

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "app" / "blocks" / "project_reasoner"

DONORS = {
    "plan_executor.py": ("app/core/plan_executor.py", {
        "from .schemas.cpm import": "from app.schemas.cpm import",
        "from .schemas.execution_plan import": "from app.schemas.execution_plan import",
        "from .schemas.project_session import": "from app.schemas.project_session import",
        "from .pm_computations import": "from app.lib.pm_computations import",
    }),
    "pm_computations.py": ("app/lib/pm_computations.py", {
        "from .schemas.cpm import": "from app.schemas.cpm import",
        "from .excel_templates import": "from app.lib.excel_templates import",
    }),
    "excel_templates.py": ("app/lib/excel_templates.py", {}),
    "prompts.py": ("app/prompts/reasoner_system.py", {
        "from .schemas.project_session import": "from app.schemas.project_session import",
    }),
    "schemas/cpm.py": ("app/schemas/cpm.py", {}),
    "schemas/execution_plan.py": ("app/schemas/execution_plan.py", {}),
    "schemas/project_session.py": ("app/schemas/project_session.py", {}),
}


@pytest.mark.parametrize("duration,expected_critical", [(4, ["a"]), (9, ["a"])])
@pytest.mark.asyncio
async def test_packaged_reasoner_runtime_executes_cpm(duration, expected_critical):
    assert get_block("project_reasoner").__name__ == "ProjectReasonerBlock"
    session = ProjectSession(id="p1", data={"activities": [
        {"id": "a", "name": "A", "duration": duration, "dependencies": []},
        {"id": "b", "name": "B", "duration": 1, "dependencies": ["a"]},
    ]})
    plan = ExecutionPlan(steps=[PlanStep(type="compute_cpm")])
    result = await PlanExecutor().run(plan, session)
    assert result.status == "success"
    assert session.data["cpm_results"]["critical_path"] == expected_critical
    assert session.data["cpm_results"]["project_duration"] == duration


@pytest.mark.parametrize("rel,allowed_prefixes", [
    ("block.py", (".", "app.blocks", "app.core")),
    ("plan_executor.py", (".", "app.blocks", "app.core")),
    ("pm_computations.py", (".", "app.blocks", "app.core")),
    ("excel_templates.py", (".", "app.blocks", "app.core")),
    ("prompts.py", (".", "app.blocks", "app.core")),
])
def test_packaged_modules_only_import_cloner_carried_namespaces(rel, allowed_prefixes):
    tree = ast.parse((PKG / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            if node.module and node.module.startswith("app."):
                assert node.module.startswith(allowed_prefixes), f"{rel} imports {node.module}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("app."):
                    assert alias.name.startswith(allowed_prefixes)


@pytest.mark.parametrize("rel,donor,restore", [(rel, donor, restore) for rel, (donor, restore) in DONORS.items()])
def test_packaged_modules_match_canonical_store_sources(rel, donor, restore):
    text = (PKG / rel).read_text(encoding="utf-8")
    for packaged, canonical in restore.items():
        assert packaged in text
        text = text.replace(packaged, canonical)
    assert text == (ROOT / donor).read_text(encoding="utf-8")
