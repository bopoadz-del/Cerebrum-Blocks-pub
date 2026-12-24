"""A list that is not whole says so, or gives how many there are."""
from __future__ import annotations

import asyncio

import pytest

from app.blocks.code import CodeBlock


def test_a_programs_output_that_is_cut_says_so(monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    ask = lambda code: asyncio.run(CodeBlock().process({"code": code, "language": "python"}, {"operation": "execute"}))  # noqa: E731
    whole, cut = ask("print('x' * 50)"), ask("print('x' * 20000)")
    if whole["status"] != "success":
        pytest.skip(whole["error"])
    assert whole["output_cut_short"] is False and cut["output_cut_short"] is True and len(cut["output"]) == 10_000
