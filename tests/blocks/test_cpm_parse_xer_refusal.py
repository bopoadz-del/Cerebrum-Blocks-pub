"""parse_xer must refuse text that is not a Primavera .xer export.

Regression: a non-.xer blob (prose, a bare number, unrelated JSON) used to
return an 'ok' envelope with an empty activities list — success on nothing.
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("ENV", "test")

from app.blocks.cpm_engine import CpmEngineBlock


def _run(coro):
    return asyncio.run(coro)


_MINI_XER = "\n".join([
    "ERMHDR\t7.0\t2024-01-01\tProject\tadmin\tA\tdb\tPM\tUSD",
    "%T\tTASK",
    "%F\ttask_id\tproj_id\ttask_code\ttask_name\ttask_type\tstatus_code"
    "\ttarget_start_date\ttarget_end_date\ttarget_drtn_hr_cnt\tclndr_id",
    "%R\t1000\t1\tA\tMobilise\tTT_Task\tTK_NotStart\t2024-01-01\t2024-01-05\t40\t1",
    "%R\t1001\t1\tB\tExcavate\tTT_Task\tTK_NotStart\t2024-01-06\t2024-01-08\t24\t1",
    "%E",
])


def test_parse_xer_refuses_prose():
    b = CpmEngineBlock()
    r = _run(b.process({"action": "parse_xer", "text": "this is not an xer file at all"}))
    assert r["status"] == "refused", r
    assert "xer" in r["error"].lower()


def test_parse_xer_refuses_bare_number_and_json():
    b = CpmEngineBlock()
    for blob in ("12345", '{"a": 1, "b": 2}'):
        r = _run(b.process({"action": "parse_xer", "text": blob}))
        assert r["status"] == "refused", (blob, r)


def test_parse_xer_refuses_empty_and_spaces():
    b = CpmEngineBlock()
    for blob in ("", "    "):
        r = _run(b.process({"action": "parse_xer", "text": blob}))
        assert r["status"] == "refused", (blob, r)


def test_parse_xer_still_parses_a_real_xer():
    b = CpmEngineBlock()
    r = _run(b.process({"action": "parse_xer", "text": _MINI_XER}))
    assert r["status"] == "ok", r
    acts = r["result"]["activities"]
    assert len(acts) == 2
    assert {a["id"] for a in acts} == {"A", "B"}


def test_parse_xer_full_refuses_prose_but_parses_real():
    b = CpmEngineBlock()
    bad = _run(b.process({"action": "parse_xer_full", "text": "nope"}))
    assert bad["status"] == "refused", bad
    good = _run(b.process({"action": "parse_xer_full", "text": _MINI_XER}))
    assert good["status"] == "ok", good
    assert good["result"]["activities"]
