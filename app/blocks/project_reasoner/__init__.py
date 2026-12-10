"""Project Reasoner block package: agent, plan executor, PM schemas and CPM computations.

Self-contained so a Factory clone of the Collector's list carries the whole runtime.
Canonical host paths (app/core/plan_executor.py, app/schemas/, app/lib/pm_computations.py,
app/prompts/reasoner_system.py) stay in sync with this package.
"""

from .block import ProjectReasonerBlock, _build_sources_from_excerpts, _extract_json

__all__ = [
    "ProjectReasonerBlock",
    "_build_sources_from_excerpts",
    "_extract_json",
]
