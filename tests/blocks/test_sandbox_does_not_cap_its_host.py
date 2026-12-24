"""The in-process sandbox must not leave a memory cap on its host.

It used to exec() in the host process, so RLIMIT_AS set there landed on the
host -- the API server of whatever platform cloned this block -- and it
restored neither the soft nor the hard limit: one sandboxed call capped the
whole process for life. Code now runs in a process of its own, which alone is
limited. Seen as a MemoryError cascade that took a full CI run down
right after tests/blocks/test_sandbox_isolated_requires_runner.py.
"""

from __future__ import annotations

import asyncio

import pytest

resource = pytest.importorskip("resource", reason="RLIMIT_AS is Unix-only")


@pytest.fixture(autouse=True)
def _the_operator_allows_code_here(monkeypatch):
    monkeypatch.delenv("SANDBOX_RUNNER_URL", raising=False)
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")


def _run(code: str):
    from app.blocks.sandbox import SandboxBlock, SandboxPolicy

    block = SandboxBlock()
    # Far above any real process: these tests are about the limit not landing
    # here, not about it biting.
    policy = SandboxPolicy(max_memory_mb=64 * 1024)
    return asyncio.run(block._execute_python(code, policy, {}))


def test_the_hosts_limit_is_exactly_what_it_was():
    before = resource.getrlimit(resource.RLIMIT_AS)

    out = _run("result = 1 + 1")

    assert out["success"] is True and out["result"] == 2
    assert resource.getrlimit(resource.RLIMIT_AS) == before


def test_the_limit_is_restored_when_the_code_raises():
    before = resource.getrlimit(resource.RLIMIT_AS)

    out = _run("raise ValueError('boom')")

    assert out["success"] is False
    assert resource.getrlimit(resource.RLIMIT_AS) == before


def test_the_hard_limit_is_never_lowered():
    """A non-root process cannot raise a hard limit back. Ever."""
    hard_before = resource.getrlimit(resource.RLIMIT_AS)[1]

    _run("result = 0")

    assert resource.getrlimit(resource.RLIMIT_AS)[1] == hard_before
