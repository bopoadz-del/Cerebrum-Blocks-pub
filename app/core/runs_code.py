"""The blocks a request must not reach through another block.

A block that hands its input on to a block named in the request (failover, traffic_manager) is no way to one that runs
code, opens the machine or itself calls whatever block it is told to: the product calls those by name, never a request.
``tests/older/test_share_4.py`` reads the sources and fails when a block that runs code is missing here.
"""

from __future__ import annotations

from typing import Iterable, Optional

RUNS_CODE = frozenset({
    "code", "sandbox", "formula_executor", "formula_executor_v2", "library_container", "libraries", "kernel_harness",
    "workbench", "subprocess_env_guard", "sympy_reasoning",
})
CALLS_ANY_BLOCK = frozenset({
    "orchestrator", "smart_orchestrator", "workflow", "workflow_scheduler", "agent_swarm", "async_processor",
    "jetson_gateway", "notification", "failover", "traffic_manager", "validation",
})


def refused(names: Iterable[str]) -> Optional[str]:
    """Why these blocks are not handed a request, or None when each may be."""
    held = sorted({name for name in names if name in RUNS_CODE | CALLS_ANY_BLOCK})
    if not held:
        return None
    return (f"{', '.join(held)}: a request is not handed on to a block that runs code or calls other blocks; "
            "the product calls such a block itself")
